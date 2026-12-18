# SPDX-License-Identifier: AGPL-3.0-or-later
"""When a mailbox or board message is labelled "unverified", "unattested" or
"agent mail" (bead nexus-ggmg7, F3 step 2c, JDR-002; wording revised by Sam on
2026-10-22, nexus-ohvpe and nexus-syylf).

``from`` on a tuple is a claim the writer typed. ``sender_session`` is a fact
the engine wrote: the session id of the minted session token the write came in
under, set on INSERT only and never a reason to refuse a write. This module is
the one decision that compares them, so every renderer (the mailbox drain hook,
both copies, and the channel push) labels the same rows.

STDLIB ONLY. The drain hook runs on every prompt, so its
import cost is measured, and its plugin copy cannot import ``nexus``.
``conexus/hooks/scripts/_tuple_sender.py`` is a byte-identical copy of this
file, pinned by ``tests/test_tuple_sender_label.py``; edit both.

THE TABLE (``stamp_known`` is whether the row carried the ``sender_session``
key at all):

* key absent (an engine that predates the stamp, or a client row that never saw
  the field): no label. Labelling every message across an engine/client skew
  would teach readers to ignore the label.
* no ``from`` claim: no label. There is nothing to compare.
* ``from`` equals the stamp (two UUIDs compare case-insensitively): no label.
* stamp null (or not a string): ``unattested``. Null means any of: no live
  minted session at write time (including a stale token the client dropped), a
  reply row written by an engine before nexus-g2ckl (engine v0.1.163 stamps
  the acker's session on an ack reply row), a row that predates the column, or
  a writer that is not session-bound (a CI board post). The label cannot tell
  which, so renderers say "no session on record" for this case, never "does
  not match".
* ``from`` is an identity id (``i`` plus digits, RDR-253 Step 5) and the receiver can name the identity the stamped
  session is bound to from a local file or the engine session index and it is that identity: no label.
  An identity the stamped session is not bound to, or one the receiver cannot resolve, reads ``unverified`` like
  any other claim the stamp does not back.
* ``from`` is an agent id (``a`` plus 16 hex) and the row is stamped with a
  canonical UUID: it can never equal a session, so it reads
  ``agent mail, sent under session <S>``. Subagents share the parent's token
  (JDR-001), so that is the most the stamp can say about one; the mailbox
  skill tells subagents to send this way, so the word is not "unverified".
* anything else that differs: ``unverified``, now the only case that uses
  the word: the claim differs from a session the engine wrote down.

A null stamp stays labelled, never silent, or a forger who omits the session
header would get no label.

The session id appears in a label only when the stamp is a canonical UUID.
The engine stores whatever string the minted token carried, so a stamp is
attacker-chosen text; one with a newline in it must not reach text the reader
is told to trust. An agent-id claim with any other stamp reads a bare ``unverified``.

NO LABEL IS NOT VERIFICATION. Any data-token holder can mint a session token
for any session id, so a match says the writer presented the claimed session's
token, not that it is that session. The label catches a careless or naive
forgery; the tenant is still the security boundary (JDR-002).
"""
from __future__ import annotations

import time
from collections.abc import Callable

UNVERIFIED = "unverified"
UNATTESTED = "unattested"
AGENT_MAIL = "agent mail"

#: Seconds one drain or batch may spend on sender lookups in :func:`sender_resolver`; ``mail_peek`` budgets for it under the hook's timeout.
SENDER_LOOKUP_S: float = 0.5

#: Why a row is unverified, for renderers that word each case differently.
CASE_MISMATCH = "mismatch"  # the claim differs from a session the engine wrote down
CASE_UNRESOLVED = "unresolved"  # no current binding available for an identity claim
CASE_NULL = "null"  # the engine has no session on record for the writer
CASE_AGENT = "agent"  # the claim is an agent id; the stamp is a canonical UUID

_HEX = frozenset("0123456789abcdef")
_UUID_HYPHENS = (8, 13, 18, 23)


def _is_uuid(value: str) -> bool:
    """Canonical 36-character form only, either case."""
    if len(value) != 36:
        return False
    lowered = value.lower()
    return all(
        (c == "-") if i in _UUID_HYPHENS else (c in _HEX) for i, c in enumerate(lowered)
    )


def _is_agent_id(value: str) -> bool:
    """``a`` plus 16 hex, the subagent id shape."""
    return len(value) == 17 and value[0] == "a" and all(c in _HEX for c in value[1:])


def _is_identity_id(value: str) -> bool:
    """``i`` plus ASCII digits, the identity id shape (RDR-253)."""
    return len(value) > 1 and value[0] == "i" and value[1:].isascii() and value[1:].isdigit()


def _same_session(claimed: str, stamped: str) -> bool:
    if _is_uuid(claimed) and _is_uuid(stamped):
        return claimed.lower() == stamped.lower()
    return claimed == stamped


def canonical_session(stamp) -> str | None:
    """The stamp when it is a canonical UUID string, else ``None``. The only
    form a renderer may put in text the reader is told to trust."""
    return stamp if isinstance(stamp, str) and _is_uuid(stamp) else None


def _indexed_identity(session: str, view: object) -> str:
    """A historical index entry alone does not establish a current binding."""
    if not isinstance(view, dict) or view.get("session_id") != session:
        return ""
    generation = view.get("generation")
    if (type(generation) is not int or generation < 1 or type(view.get("current_generation")) is not int
            or generation != view["current_generation"] or view.get("state") != "live" or view.get("liveness") != "live"):
        return ""
    identity = view.get("identity")
    return identity if isinstance(identity, str) and _is_identity_id(identity) else ""


def sender_resolver(
    local: Callable[[str], str], fetch: Callable[[str, float], object], *, deadline: float | None = None,
) -> Callable[[str], str]:
    """Resolve only sender labels, never the receiver's mailbox or authority to act.

    A standalone sender has no file on the receiver's host. Consult the session
    index on a local miss only. Cache hits and misses for this drain or batch
    and share :data:`SENDER_LOOKUP_S` of lookup time, reserving the drain's ack budget.
    """
    seen: dict[str, str] = {}
    remaining = SENDER_LOOKUP_S

    def resolve(session: str) -> str:
        nonlocal remaining
        if not _is_uuid(session):
            return ""
        if session in seen:
            return seen[session]
        seen[session] = local(session)
        if not seen[session]:
            start = time.monotonic()
            budget = remaining if deadline is None else min(remaining, deadline - start - 0.4)
            if budget >= 0.1:
                try:
                    seen[session] = _indexed_identity(session, fetch(session, budget))
                finally:
                    remaining -= time.monotonic() - start
        return seen[session]

    return resolve


def sender_case(sender_from, sender_session, *, stamp_known: bool = True, identity_of=None) -> str | None:
    """``None`` for no label, else one of ``CASE_MISMATCH``, ``CASE_NULL``,
    ``CASE_UNRESOLVED``, ``CASE_AGENT``. See the module table. *identity_of* is ``session id -> identity id or ""``, called only for an
    identity-shaped ``from`` whose stamp is a canonical UUID; a raise is "not resolved"."""
    if not stamp_known:
        return None
    if sender_from is None or sender_from == "":
        return None
    if not isinstance(sender_session, str) or not sender_session:
        return CASE_NULL
    if isinstance(sender_from, str):
        if _same_session(sender_from, sender_session):
            return None
        if _is_identity_id(sender_from) and _is_uuid(sender_session):
            try:
                bound = identity_of(sender_session) if identity_of is not None else ""
            except Exception:  # noqa: BLE001 -- an unreadable binding is an unresolved one: the claim stays unverified
                bound = ""
            if not bound:
                return CASE_UNRESOLVED
            if bound == sender_from:
                return None
        if _is_agent_id(sender_from) and _is_uuid(sender_session):
            return CASE_AGENT
    return CASE_MISMATCH


def case_word(case: str) -> str:
    """The label's leading word for a case: ``unattested`` for null, ``agent mail``
    for an agent id, ``unverified`` for a mismatch."""
    if case == CASE_NULL:
        return UNATTESTED
    if case == CASE_AGENT:
        return AGENT_MAIL
    return UNVERIFIED


def sender_label(sender_from, sender_session, *, stamp_known: bool = True, identity_of=None) -> str | None:
    """The label for one message, or ``None`` for no label. See the module table."""
    case = sender_case(sender_from, sender_session, stamp_known=stamp_known, identity_of=identity_of)
    return _label(case, sender_session)


def _label(case: str | None, sender_session: object) -> str | None:
    if case is None:
        return None
    if case == CASE_AGENT:
        return f"{AGENT_MAIL}, sent under session {sender_session}"
    return case_word(case)


def sender_tag(row: dict, dims: dict, identity_of: Callable[[str], str]) -> str:
    """Drain header suffix. An unavailable binding is not a confirmed mismatch."""
    session = row.get("sender_session")
    case = sender_case(dims.get("from"), session, stamp_known="sender_session" in row, identity_of=identity_of)
    if case == CASE_UNRESOLVED:
        return f" [{UNVERIFIED}] (binding unavailable)"
    label = _label(case, session)
    return f" [{label}]" if label else ""
