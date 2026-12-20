# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ci_push_claim``: a Codex thread claims the push it made, so it owns the CI failure that push causes (nexus-o5x5r).

A push from a Codex shell has no pusher: the shell holds no identity, so its record is unstamped and a red on it goes to the
CI board's leader. ``scripts/git-push-develop.sh`` writes the sha256 of a one-time code into that record (``claim_sha256``) and
prints the code once, in the call this tool answers. The tool writes a second row for the same tip, carrying the code and
stamped by the thread's own identity. The engine counts that thread as the pusher only when the code hashes to the record's
commitment, both rows name the same base and the stamp maps to an identity (``PushChain.pusherOf``). The tool records and
decides nothing: the owner is decided when CI goes red.

Refused, with the reason, and nothing written: no Codex thread, no bound identity, a base, sha or code of the wrong shape, no
push record for the tip, a record with no commitment, a code that does not match it, a tip an owner row already covers, and a
tip that is already attributed (the thread's own claim is a success, with no second row). After the write the tool reads the
rows once more: a red that opened in between is "too late", and the report says whether the stamp landed and which claim stands.

The code is never logged and never echoed: no message here carries it, and an error text from below has it scrubbed.
Only registered under ``NX_MCP_HOST=codex`` (:func:`register_if_codex`); a Claude host has the tool in no list.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

import structlog
from pydantic import Field

from nexus import ci_push_gate, ci_reds

_log = structlog.get_logger(__name__)

TOOL_NAME = "ci_push_claim"
#: Rows of a subspace one claim reads, newest first (the push gate's own figure).
READ_ROWS = 300

_BASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
_CODE = re.compile(r"[0-9a-fA-F]{32}")
_HASH = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """A claim the tool declines to write; its text is the whole answer."""


@dataclass
class Deps:
    """What the tool reads from the world, so a test can stand in for each part."""

    #: The client thread of the call being served, or None outside a Codex call.
    thread: Callable[[], str | None]
    #: The identity id of the call's own thread, or "".
    identity: Callable[[], str]
    #: Who holds the identity this thread is waiting for (``pid 4101``), or "".
    held_by: Callable[[], str]
    #: The tuple store: ``rd(subspace, keys, n=, order=)`` and ``out(subspace, keys, dims, body, nonce=)``.
    store: Callable[[], Any]
    #: Names the identity a stamped row counts for.
    resolver: Callable[[], ci_reds.AckResolver]
    #: A fresh nonce for the claim row.
    nonce: Callable[[], str] = field(default=lambda: f"claim-{uuid.uuid4().hex}")


def _call_identity() -> str:
    """The identity of the call's own thread, "" while it has none (``call_identity`` answers None, or a no-call sentinel)."""
    from nexus.mcp import thread_identity  # noqa: PLC0415 -- deferred: the module installs state at import

    who = thread_identity.call_identity()
    return who if isinstance(who, str) else ""


def default_deps() -> Deps:
    from nexus.mcp import thread_identity  # noqa: PLC0415 -- deferred: the module installs state at import

    return Deps(thread=thread_identity.current_thread, identity=_call_identity, held_by=thread_identity.held_by,
                store=_T2Store, resolver=ci_push_gate.default_resolver)


class _T2Store:
    """The T2 tuple store of this MCP server, reads and the write each through the call's own path (so the write is stamped by
    the thread's identity, as ``tuple_out`` is)."""

    def rd(self, subspace: str, keys: dict[str, str], *, n: int, order: str) -> list[Any]:
        from nexus.mcp_infra import t2_ctx  # noqa: PLC0415 -- deferred: server import cost

        with t2_ctx() as db:
            return list(db.tuples.rd(subspace, keys, n=n, order=order))

    def out(self, subspace: str, keys: dict[str, str], dims: dict[str, str], body: str, *, nonce: str) -> str:
        from nexus.mcp_infra import t2_index_write  # noqa: PLC0415 -- deferred: server import cost

        return str(t2_index_write(lambda db: db.tuples.out(subspace, keys, dims, body, nonce=nonce), op=TOOL_NAME))


def _created(row: Any) -> tuple[str, str]:
    return (str(getattr(row, "created_at", "") or ""), str(getattr(row, "id", "") or ""))


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _body(row: Any) -> dict[str, Any]:
    return ci_reds.json_body(row)


def _tip_rows(rows: list[Any], sha: str) -> list[Any]:
    """The push rows of *sha*, earliest first."""
    return sorted((r for r in rows if str((getattr(r, "dims", None) or {}).get("sha") or "").lower() == sha), key=_created)


def _claims(code_hash: str, base_of_record: str, later: list[Any]) -> list[Any]:
    """The later rows whose ``claim`` hashes to *code_hash* and whose base is the record's, earliest first."""
    out = []
    for r in later:
        b = _body(r)
        claim = b.get("claim")
        if (isinstance(claim, str) and _CODE.fullmatch(claim) and _hash(claim) == code_hash
                and b.get("base") == base_of_record):
            out.append(r)
    return out


def _covering_owner(owner_rows: list[Any], sha: str) -> str | None:
    """The owner of the open red that covers *sha* (as its tip or one of its suspects), else None. "the leader" when the row names none."""
    red = ci_push_gate._open_red(list(owner_rows))
    if red is None:
        return None
    _at, latest_row, latest = red.rows[-1]
    tip = str((latest_row.dims or {}).get("sha") or "").lower()
    if sha != tip and sha not in ci_push_gate._suspects(red):
        return None
    return str(latest.get("owner_alias") or latest.get("owner") or "the leader")


def _who(resolver: ci_reds.AckResolver, row: Any) -> str | None:
    """The identity *row*'s stamp maps to; a stamp that cannot be looked up is refused, never guessed."""
    who, known = resolver.identity_of(row)
    if not known:
        raise Refused("a stamp could not be looked up (the identity service did not answer), so it is not known whether this push "
                      "already has an owner; try again")
    return who


def _claim(base: str, sha: str, code: str, deps: Deps) -> str:
    if deps.thread() is None:
        raise Refused("this is not a Codex thread's call: there is no thread to name as the pusher")
    identity = deps.identity()
    if not identity:
        held = deps.held_by()
        raise Refused("this thread holds no identity, so the engine cannot name it the pusher"
                      + (f" (its identity is held by {held}; it is taken up here when that process ends)" if held else ""))
    base, sha, code = base.strip(), sha.strip().lower(), code.strip().lower()
    if not _BASE.fullmatch(base) or "--" in base:
        raise Refused("base is the CI board's topic of the branch (for develop, nexus-develop)")
    if not _SHA.fullmatch(sha):
        raise Refused("sha is the 40 hex digits of the pushed tip")
    if not _CODE.fullmatch(code):
        raise Refused("code is the 32 hex digits the push script printed")
    store = deps.store()
    push_sub, owner_sub = f"board/ci/{base}--push", f"board/ci/{base}--owner"
    topic = f"{base}--push"
    rows = _tip_rows(list(store.rd(push_sub, {"topic": topic}, n=READ_ROWS, order="desc")), sha)
    if not rows:
        raise Refused(f"there is no push record for {sha[:12]} on {base}: the push script wrote none, so there is nothing to claim "
                      "(a red on it goes to the leader)")
    earliest, later = rows[0], rows[1:]
    record = _body(earliest)
    commitment = record.get("claim_sha256")
    if not isinstance(commitment, str) or not _HASH.fullmatch(commitment.lower()):
        raise Refused(f"the push record of {sha[:12]} carries no claim commitment: it was not made by a Codex push script that can be "
                      "claimed (a red on it goes to the leader)")
    code_hash = _hash(code)
    if code_hash != commitment.lower():
        raise Refused(f"that code does not match the push record of {sha[:12]}")
    record_base = record.get("base")
    if not isinstance(record_base, str) or not record_base:
        raise Refused(f"the push record of {sha[:12]} names no base (the tip the push replaced), so a claim cannot be matched to it")
    resolver = deps.resolver()
    pusher = _who(resolver, earliest)
    if pusher is not None:
        if pusher == identity:
            return f"CLAIMED {sha[:12]} on {base}: its push record is already stamped by you ({identity}); nothing was written. {_NEXT}"
        raise Refused(f"{sha[:12]} is already attributed to {pusher}: its push record names its pusher")
    for row in _claims(code_hash, record_base, later):
        holder = _who(resolver, row)
        if holder == identity:
            return (f"CLAIMED {sha[:12]} on {base}: you ({identity}) already hold the claim (row {str(row.id)[:12]}); nothing was "
                    f"written. {_NEXT}")
        if holder is not None:
            raise Refused(f"{sha[:12]} was already claimed by {holder}")
    owner = _covering_owner(list(store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")), sha)
    if owner is not None:
        raise Refused(f"too late, {owner} has it: the open red already covers {sha[:12]}, and a claim cannot move an owner")
    dims = {"from": identity, "kind": "push", "sha": str((earliest.dims or {}).get("sha") or sha)}
    row_id = store.out(push_sub, {"topic": topic}, dims, json.dumps({"base": record_base, "claim": code}), nonce=deps.nonce())
    return _report(store, resolver, base, sha, identity, str(row_id), record_base, code_hash, owner_sub, push_sub, topic)


_NEXT = ("The owner is decided when CI goes red. Stay in this turn on the `nx ci wait` command the push printed until CI ends; "
         "if it goes red, the failure is yours to fix.")


def _report(store: Any, resolver: ci_reds.AckResolver, base: str, sha: str, identity: str, row_id: str, record_base: str,
            code_hash: str, owner_sub: str, push_sub: str, topic: str) -> str:
    """What the write did, from a second read: too late, whether the stamp landed, and which claim stands."""
    owner = _covering_owner(list(store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")), sha)
    if owner is not None:
        return (f"TOO LATE, {owner} has it: a red opened on {sha[:12]} before this claim landed (row {row_id[:12]}), and a claim "
                "cannot move an owner. Leave the red to its owner unless it is handed to you.")
    rows = _tip_rows(list(store.rd(push_sub, {"topic": topic}, n=READ_ROWS, order="desc")), sha)
    mine = next((r for r in rows if str(getattr(r, "id", "")) == row_id), None)
    head = f"CLAIM WRITTEN {sha[:12]} on {base}: identity {identity}, row {row_id[:12]}"
    if mine is None:
        return f"{head}. The row could not be read back, so whether it counts is not known; ask the leader to check the board."
    who, known = resolver.identity_of(mine)
    if not known:
        return f"{head}. The stamp could not be looked up, so whether it counts is not known; ask the leader to check the board."
    if who is None:
        return (f"{head}, but its stamp maps to no identity, so the engine will NOT count it and a red on this push goes to the "
                "leader. Do not call the tool again with the same code from another session.")
    stands = _claims(code_hash, record_base, rows[1:])
    first = stands[0] if stands else None
    if first is not None and str(first.id) != row_id:
        winner, _ = resolver.identity_of(first)
        return (f"{head}, stamp landed, but an earlier claim of this push stands"
                + (f" ({winner})" if winner else "") + ": the engine counts the earliest, so a red on it is not yours.")
    return f"{head}, stamp landed. You are the pusher of record. {_NEXT}"


def claim(base: str, sha: str, code: str, deps: Deps | None = None) -> str:
    """The tool's answer for one call. Never raises, and never carries *code*."""
    try:
        return _claim(base, sha, code, deps or default_deps())
    except Refused as why:
        _log.info("ci_push_claim_refused", base=str(base)[:64], sha=str(sha)[:12])
        return f"ci_push_claim refused: {why}"
    except Exception as exc:  # noqa: BLE001 -- the tool boundary: the answer says what failed, logged without the code
        text = f"{type(exc).__name__}: {exc}"
        for secret in {str(code), str(code).strip().lower()}:
            if secret:
                text = text.replace(secret, "<code>")
        _log.warning("ci_push_claim_failed", base=str(base)[:64], sha=str(sha)[:12], error_type=type(exc).__name__)
        return f"ci_push_claim failed: {text[:400]}"


def ci_push_claim(
    base: Annotated[str, Field(description="The CI board topic of the branch, as the push printed it (nexus-develop).")],
    sha: Annotated[str, Field(description="The pushed tip, 40 hex digits.")],
    code: Annotated[str, Field(description="The one-time code the push script printed, 32 hex digits.")],
) -> str:
    """Claim the develop push you made, so its CI failure is yours. Use the call the push printed, once, before you wait for CI.

    Writes one row and decides nothing: the owner is decided when CI goes red. Refused after a red covers the tip.
    """
    return claim(base, sha, code)


def register_if_codex(server: Any) -> bool:
    """Register the tool on *server* when ``NX_MCP_HOST`` names Codex; True when it did."""
    from nexus.mcp import codex_profile  # noqa: PLC0415 -- deferred: the profile module is a sibling

    if not codex_profile.is_codex_host():
        return False
    server.tool(title="Claim Push", annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
                structured_output=False)(ci_push_claim)
    return True
