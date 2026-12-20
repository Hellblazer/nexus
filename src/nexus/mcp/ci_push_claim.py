# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ci_push_claim``: a Codex thread claims the push it made, so it owns the CI failure that push causes (nexus-o5x5r).

A push from a Codex shell has no pusher: the shell holds no identity, so its record is unstamped and a red on it goes to the
CI board's leader. ``scripts/git-push-develop.sh`` writes the sha256 of a one-time code into that record (``claim_sha256``) and
prints the code once, in the call this tool answers. The tool writes a second row for the same tip, carrying the code and
stamped by the thread's own identity. The engine counts that thread as the pusher only when the code hashes to the record's
commitment, both rows name the same base and the stamp maps to an identity (``PushChain.pusherOf``). The tool records and
decides nothing: the owner is decided when CI goes red.

Refused, with the reason, and nothing written: no Codex thread, a delegated agent's thread (Codex sends ``_meta.sessionId``, the root
thread's id, beside ``threadId``; they differ for a spawned, a nested and a forked child, ``tests/test_codex_thread_tree_live.py``),
no bound identity, a base, sha or code of the wrong shape, no push record for the tip, a record with no commitment, a code that does
not match it, and a tip an open red already covers ("too late"; the answer is different when the red's owner is the caller).
Nothing else: who the pusher is, an earlier claim, a stamped record, are the engine's rule, which this tool does not replay. After the
write it reads its own row back and reports the row id, whether its stamp maps to an identity (a stamp that does not says that calling
again from this session is fine), a red that opened meanwhile, and an earlier matching claim from a mapped identity.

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
    #: True for a call from a delegated agent's thread (Codex sends ``_meta.sessionId``, the root thread's id, beside ``threadId``;
    #: they differ for a spawned, a nested and a forked child, and are equal for the thread the user talks to).
    is_child: Callable[[], bool]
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


def _is_child() -> bool:
    """Whether the call's thread is a descendant of the thread the user talks to: its session id (its own thread's) is not the
    tree's (the root thread's). A call that names no sessionId is scoped by its threadId, so it is never a child."""
    from nexus.mcp import thread_identity  # noqa: PLC0415 -- deferred: the module installs state at import

    own, tree = thread_identity.call_session_id(), thread_identity.call_tree_session_id()
    return own is not None and tree is not None and own != tree


def default_deps() -> Deps:
    from nexus.mcp import thread_identity  # noqa: PLC0415 -- deferred: the module installs state at import

    return Deps(thread=thread_identity.current_thread, identity=_call_identity, is_child=_is_child, held_by=thread_identity.held_by,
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


def _earlier_claims(code_hash: str, record_base: str, earlier: list[Any]) -> list[Any]:
    """The rows before the caller's own whose ``claim`` hashes to *code_hash* and whose base is the record's: a report, not the
    engine's rule (which also needs the stamp to map; see :func:`_standing`)."""
    out = []
    for r in earlier:
        b = _body(r)
        claim = b.get("claim")
        if (isinstance(claim, str) and _CODE.fullmatch(claim) and _hash(claim) == code_hash
                and b.get("base") == record_base):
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
    return str(latest.get("owner") or "the leader")


def _claim(base: str, sha: str, code: str, deps: Deps) -> str:
    if deps.thread() is None:
        raise Refused("this is not a Codex thread's call: there is no thread to name as the pusher")
    if deps.is_child():
        raise Refused("this call comes from a delegated agent's thread. Only the thread the user talks to claims a push: hand the "
                      "PUSH_CLAIM lines back in your report, and that thread decides")
    identity = deps.identity()
    if not identity:
        held = deps.held_by()
        raise Refused("this thread holds no identity, so the engine cannot name it the pusher"
                      + (f" (its identity is held by {held}; it is taken up here when that process ends)" if held else ""))
    base, sha, code = base.strip(), sha.strip().lower(), code.strip().lower()
    if not _BASE.fullmatch(base) or "--" in base:
        raise Refused("base is the CI board's topic of the branch, as the push's PUSH_CLAIM line names it")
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
    record = _body(rows[0])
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
    owner = _covering_owner(list(store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")), sha)
    if owner == identity:
        return f"NOT WRITTEN: the red covering {sha[:12]} on {base} is yours already ({identity}); nothing to claim."
    if owner is not None:
        raise Refused(f"too late, {owner} has it: the open red already covers {sha[:12]}, and a claim cannot move an owner")
    dims = {"from": identity, "kind": "push", "sha": str((rows[0].dims or {}).get("sha") or sha)}
    row_id = store.out(push_sub, {"topic": topic}, dims, json.dumps({"base": record_base, "claim": code}), nonce=deps.nonce())
    return _report(store, deps.resolver(), base, sha, identity, str(row_id), record_base, code_hash, owner_sub, push_sub, topic)


def _report(store: Any, resolver: ci_reds.AckResolver, base: str, sha: str, identity: str, row_id: str, record_base: str,
            code_hash: str, owner_sub: str, push_sub: str, topic: str) -> str:
    """What the write did, from a second read: the row, whether its stamp maps to an identity, a red that opened meanwhile, and
    an earlier claim from a mapped identity. It says nothing of who the pusher is: the engine decides that."""
    owner = _covering_owner(list(store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")), sha)
    if owner == identity:
        return (f"CLAIM RECORDED {sha[:12]} on {base}: row {row_id[:12]}, and the engine has already named you ({identity}) the owner of "
                "the red on it.")
    if owner is not None:
        return (f"TOO LATE, {owner} has it: a red opened on {sha[:12]} before this claim landed (row {row_id[:12]}), and a claim "
                "cannot move an owner. Leave the red to its owner unless it is handed to you.")
    rows = _tip_rows(list(store.rd(push_sub, {"topic": topic}, n=READ_ROWS, order="desc")), sha)
    head = f"CLAIM RECORDED {sha[:12]} on {base}: row {row_id[:12]}"
    mine = next((r for r in rows if str(getattr(r, "id", "")) == row_id), None)
    if mine is None:
        return f"{head}, but it could not be read back, so whether its stamp maps to an identity is not known. {_NEXT}"
    who, known = resolver.identity_of(mine)
    if not known:
        return f"{head}, but its stamp could not be looked up (the identity service did not answer), so whether it counts is not known. {_NEXT}"
    if who is None:
        return (f"{head}, but its stamp maps to no identity, so the engine will not count it and a red on this push goes to the leader. "
                "If this session has just bound its identity, call again from this session: retrying from this session is fine "
                "(a claim whose stamp maps to nobody is skipped, so the retry is not blocked by it).")
    earlier = _earlier_claims(code_hash, record_base, [r for r in rows if _created(r) < _created(mine)])
    for row in earlier:
        holder, held_known = resolver.identity_of(row)
        if held_known and holder is not None:
            return (f"{head}, stamped by {identity}. An earlier claim {'of yours' if holder == identity else f'by {holder}'} stands, and "
                    f"the engine counts the earliest valid claim. {_NEXT}")
    return f"{head}, stamped by {identity}. {_NEXT}"


_NEXT = ("The claim is recorded; if CI goes red on this push the engine names the owner (a claim counts only on an engine that has this "
         "feature). Wait for CI with the `nx ci wait` command the push printed.")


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
    base: Annotated[str, Field(description="The CI board topic of the branch, as the push's PUSH_CLAIM line printed it.")],
    sha: Annotated[str, Field(description="The pushed tip, 40 hex digits.")],
    code: Annotated[str, Field(description="The one-time code the push script printed, 32 hex digits.")],
) -> str:
    """Record your claim of the develop push you made. Use the call the push printed, once, before you wait for CI.

    Writes one row and decides nothing: the engine names the owner if CI goes red. A delegated agent does not call it.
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
