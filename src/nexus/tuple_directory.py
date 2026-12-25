# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Resolving a ``mailbox_send`` ``to`` argument to a concrete ``mailbox/<address>`` + ``address_kind``, and the default
``from`` sender.

Mail goes to an identity, not to a session (RDR-253 Phase 2, bead nexus-hczdo.2.1). ``to`` resolves as:

  - an identity id (``i`` and digits) goes straight to ``mailbox/<id>``, ``address_kind="identity"``, after one bounded
    read of its record: an id the engine has no record of is refused (a known identity nobody holds is delivered to, and a
    read that cannot answer passes the send on to the engine; :func:`identity_is_unknown`);
  - an agent id ("a" + 16 lowercase hex chars -- the ONLY shape the Agent tool's own opaque ``agent_id`` can take)
    goes to ``mailbox/<id>``, ``address_kind="agent"``;
  - a session id (a UUID) is REFUSED, naming the identity the session is bound to when the engine's session index
    knows it: a session id is not an address, because it changes at every ``/clear``;
  - anything else is a NAME, resolved through ``alias/<name>`` to a seat's identity. A retired alias inside its
    7-day grace resolves with the engine's notice; past it the engine answers 410 and the send is refused with
    "renamed to <new> on <date>". A name no seat holds is refused, and so is an ephemeral identity's display name
    (an ephemeral is reached by id only).

The ``directory/<name>`` lease (RDR-208) that used to resolve a name to a session is gone, and so is the session
mailbox it pointed at; :func:`resolve_send` never reads either.

A ``tuple_ack`` reply is checked the same way before the ack (:func:`check_reply_target`): ``mailbox/<identity id>`` for
an identity the engine has no record of, and ``mailbox/<session id>``, which no reader reads, are refused; a name, an agent
id and any other subspace are not. Raw ``tuple_out`` and the ``nx tuple`` commands have no client check; a newer
engine refuses an unknown identity for every writer (404 ``unknown_identity``), an older one accepts it.

``from`` resolution: the default is the tuple-watch session marker for this MCP server's claude ancestor
(``nexus.session_marker._read_session_marker``, written synchronously by SessionStart on every source), falling back
to ``NX_T1_SESSION_ID``, then ``NX_SESSION_ID`` (the one name a host with no Claude Code session can set in a
self-configured MCP server entry; nexus-zl1jv). ``NX_SESSION_ID`` must be a UUID, checked like ``from_address``. The
marker sits above both variables. A caller resolving none is refused rather than stamping a ``from`` that might
already be stale.
"""
from __future__ import annotations

import os
import sys
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

#: "a" + 16 lowercase hex chars -- the ONLY shape the Agent tool's own
#: opaque `agent_id` can take (it has no `name` parameter to produce
#: anything else). Confirmed against two REAL ids, not just the fixture:
#: this worktree's own claimant id ("a0b56337bc52ed773", from the
#: SubagentStart hook's "Claimant id:" line) and
#: `tests/hooks/test_subagent_stop_hook.py:288`'s fixture id
#: ("a16b397f79df79c42").
_AGENT_ID_RE = re.compile(r"^a[0-9a-f]{16}$")
#: The shape of a name ``mailbox_send`` resolves through ``alias/<name>``. A `to` outside it can never resolve,
#: so ``resolve_send`` refuses it before any engine call.
SAFE_NAME_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class DirectoryResolutionError(RuntimeError):
    """`to` or `from_address` could not be resolved to exactly one
    address. Raised before any tuple is written, so a caller that lets
    this propagate has written nothing."""


def looks_like_session_id(value: str) -> bool:
    """True when *value* parses as a UUID."""
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def looks_like_agent_id(value: str) -> bool:
    """True when *value* is "a" + 16 lowercase hex chars."""
    return bool(_AGENT_ID_RE.fullmatch(value))


_IDENTITY_ID_RE = re.compile(r"^i[0-9]+$")


def looks_like_identity_id(value: str) -> bool:
    """True when *value* is an identity id, ``i`` and digits (RDR-253)."""
    return bool(_IDENTITY_ID_RE.fullmatch(value or ""))


@dataclass(frozen=True)
class SendTarget:
    """Where a ``mailbox_send`` goes: ``mailbox/<address>`` with ``address_kind``, and the engine's notice when the
    name was a retired alias still inside its 7-day grace (RDR-253 Step 5)."""

    address: str
    address_kind: str
    notice: str = ""


#: ``alias(name)`` is ``IdentityClient.alias``: GET /v1/identity/alias/<name>.
AliasLookup = Callable[[str], Mapping[str, Any]]
def _session_id_refusal(to: str, session_identity: AliasLookup | None) -> str:
    """The refusal for a ``to`` that is a session id: names the identity the session is bound to when the session
    index says, else says to send to the receiver's identity or seat name."""
    bound = ""
    if session_identity is not None:
        try:
            bound = str(session_identity(to).get("identity") or "")
        except Exception:  # noqa: BLE001 -- a session the index cannot place (or an engine that cannot answer): the plain text
            bound = ""
    head = (
        f"{to[:64]!r} is a session id, and a session id is not a mail address: it changes at every /clear. "
        "Mail goes to the receiver's identity"
    )
    if looks_like_identity_id(bound):
        return f"{head}; that session is bound to {bound}, so send to {bound} (mailbox/{bound})"
    return f"{head}: send to its identity id (an \"i\" and digits) or its seat's name"


def resolve_send(
    to: str, alias: AliasLookup | None = None, session_identity: AliasLookup | None = None,
    record: AliasLookup | None = None,
) -> SendTarget:
    """Resolve ``to`` to the identity (or agent) mailbox it names; see the module docstring for the rules.

    *alias* is :func:`identity_alias_lookup`'s shape (``IdentityClient.alias``), *session_identity*
    :func:`identity_session_lookup`'s (``IdentityClient.session``, read only to name the identity in a session id's
    refusal), *record* :func:`identity_record_lookup`'s (``IdentityClient.show``, asked about an identity id ``to`` and
    nothing else; see :func:`refuse_unknown_identity`). A name with no *alias* lookup, an alias lookup that cannot be made, and a name no seat holds are each
    refused: nothing falls back to a session or a directory. Nothing is written by a caller that raises.
    """
    if not to:
        raise DirectoryResolutionError("to must not be empty")
    if looks_like_identity_id(to):
        refuse_unknown_identity(to, record, unknown_send_message)
        return SendTarget(to, "identity")
    if looks_like_agent_id(to):
        return SendTarget(to, "agent")
    if looks_like_session_id(to):
        raise DirectoryResolutionError(_session_id_refusal(to, session_identity))
    if not SAFE_NAME_RE.fullmatch(to):
        # nexus-3ceda.7: the engine's answer for such a name was "no template registered for subspace", which sent
        # agents to tools that do not exist.
        raise DirectoryResolutionError(
            f"{to[:64]!r} cannot be a seat's name: names are letters, digits, '.', '_' and '-', starting with a "
            "letter or digit. Send to the identity id (an \"i\" and digits) or a seat's name."
        )
    from nexus.identity.bind_client import IdentityApiError  # noqa: PLC0415 -- deferred: MCP/CLI startup cost

    if alias is None:
        raise DirectoryResolutionError(
            f"cannot resolve the name {to!r}: no identity alias lookup is available here; send to its identity id"
        )
    try:
        found = alias(to)
    except IdentityApiError as exc:
        if exc.status == 410:
            raise DirectoryResolutionError(str(exc.message or f"{to!r} was renamed")) from None
        if exc.status == 404:
            raise DirectoryResolutionError(
                f"no seat is named {to!r}. A session is reached by its seat's name or its identity id; an "
                "ephemeral identity by its id only (it has no alias, and two launches can share a display name)"
            ) from None
        raise DirectoryResolutionError(f"cannot resolve the name {to!r}: the alias lookup failed ({exc})") from None
    except Exception as exc:  # noqa: BLE001 -- no identity routes (an older engine) or unreachable: refused, never guessed
        raise DirectoryResolutionError(f"cannot resolve the name {to!r}: the alias lookup failed ({exc})") from None
    identity = str(found.get("identity") or "")
    if not looks_like_identity_id(identity):
        raise DirectoryResolutionError(f"the alias lookup for {to!r} named no identity; send to its identity id")
    return SendTarget(identity, "identity", str(found.get("notice") or ""))


#: The longest each phase of the record lookup may take. A mail tool must not wait on a slow engine for a check, and
#: the client's own default is 10 s.
RECORD_LOOKUP_TIMEOUT_S: float = 3.0


def identity_is_unknown(identity: str, record: AliasLookup | None) -> bool:
    """True only when the engine answers that it has NO record of *identity* (404 ``unknown_identity``).

    One bounded read through *record* (:func:`identity_record_lookup`). Every other outcome is False: an identity that
    is known, held or not, live or lapsed (its mailbox keeps mail for a later bind), and any lookup that could not
    answer: no lookup, an unreachable engine, a timeout, an engine without the route (a bare 404 with another code), or
    any other error. A check that could not run must not turn mail that works today into a failure, so those are
    logged (``mail_target_check_skipped``) and the mail goes ahead."""
    if record is None:
        return False
    from nexus.identity.bind_client import IdentityApiError  # noqa: PLC0415 -- deferred: MCP/CLI startup cost

    try:
        record(identity)
    except IdentityApiError as exc:
        if exc.status == 404 and exc.code == "unknown_identity":
            return True
        _log.warning("mail_target_check_skipped", identity=identity, status=exc.status, code=exc.code, error=str(exc))
    except Exception as exc:  # noqa: BLE001 -- unreachable, timed out or no credential: the mail goes ahead
        _log.warning("mail_target_check_skipped", identity=identity, error=f"{type(exc).__name__}: {exc}")
    return False


def unknown_send_message(identity: str) -> str:
    """Refusal for a ``mailbox_send`` to an identity id the engine has no record of."""
    return (
        f"the engine has no record of identity {identity[:64]!r}, so nothing was sent: mail to it would sit in "
        f"mailbox/{identity[:64]} for a receiver that does not exist. Check the id (the sender's `from` on the "
        "message you are answering carries the right one), or send to the seat's name"
    )


def refuse_unknown_identity(identity: str, record: AliasLookup | None, message: Callable[[str], str]) -> None:
    """Raise :class:`DirectoryResolutionError` with ``message(identity)`` when :func:`identity_is_unknown`. Nothing has
    been written by a caller that reaches here."""
    if identity_is_unknown(identity, record):
        raise DirectoryResolutionError(message(identity))


def _reply_not_acked_text(claim_id: str) -> str:
    """What a refused reply tells the caller to do. It says only what is known: the engine has not been asked about the
    claim, so it cannot say the claim is still held."""
    return (
        f"This call did not ack request {claim_id}: ack it again with a corrected reply, or with none "
        "(the sender's id is in `from` on the request)"
    )


def check_reply_target(
    subspace: str, keys: Any, claim_id: str, record: AliasLookup | None, session_identity: AliasLookup | None = None,
) -> None:
    """Refuse a ``tuple_ack`` reply that mail can never reach: ``mailbox/<identity id>`` for an identity the engine has no
    record of, and ``mailbox/<session id>``.

    Run BEFORE the ack, so a refusal consumes nothing. The address checked is the subspace's and the ``to`` key's
    (a ``keys`` that is not an object has no ``to``, and ``tuple_ack`` refuses it before this runs). A session id
    is always refused: every reader (the prompt drain hook, the channel waiter, ``nx tuple wait``, the Codex wake) reads
    the identity mailbox only. *session_identity* (:func:`identity_session_lookup`'s shape) is read only to name the
    identity the session is bound to, as in :func:`_session_id_refusal`; when it cannot answer the refusal is the plain
    text. A name, an agent id and a subspace that is not a mailbox are not checked: nothing here can say they are wrong."""
    if not str(subspace).startswith("mailbox/"):
        return
    to = keys.get("to") if isinstance(keys, Mapping) else None
    seen: list[str] = []
    for candidate in (subspace.removeprefix("mailbox/"), str(to or "")):
        if candidate and candidate not in seen:
            seen.append(candidate)
    for address in seen:
        if looks_like_session_id(address):
            raise DirectoryResolutionError(
                f"{_session_id_refusal(address, session_identity)}. The reply to mailbox/{address[:64]} was not "
                f"written. {_reply_not_acked_text(claim_id)}"
            )
    for address in seen:
        if looks_like_identity_id(address):
            refuse_unknown_identity(address, record, lambda i: (
                f"the engine has no record of identity {i[:64]!r}, so the reply to mailbox/{i[:64]} was not written. "
                f"{_reply_not_acked_text(claim_id)}"
            ))


def identity_alias_lookup() -> AliasLookup:
    """``IdentityClient.alias`` for this host's engine. The client is built, used and closed inside each lookup, so
    a send to an identity or agent id (which :func:`resolve_send` never looks up) builds none, and none is left
    open. A host with no endpoint or credential raises from the lookup, which :func:`resolve_send` refuses."""

    def lookup(name: str) -> Mapping[str, Any]:
        from nexus.identity.bind_client import IdentityClient  # noqa: PLC0415 -- deferred: MCP/CLI startup cost

        client = IdentityClient.from_config()
        try:
            return client.alias(name)
        finally:
            client.close()

    return lookup


def identity_session_lookup(timeout: float | None = None) -> AliasLookup:
    """``IdentityClient.session`` for this host's engine: the session index, a session id in, ``{"identity": ...}`` out;
    the same index the engine reads to map a row's sender-session stamp. Built, used and closed inside each lookup, like
    :func:`identity_alias_lookup`. A session the index does not know raises ``IdentityApiError`` 404. *timeout* bounds
    each phase of the read (the client's own default when None)."""

    def lookup(session_id: str) -> Mapping[str, Any]:
        from nexus.identity.bind_client import DEFAULT_TIMEOUT_S, IdentityClient  # noqa: PLC0415 -- deferred: MCP/CLI startup cost

        client = IdentityClient.from_config(timeout=DEFAULT_TIMEOUT_S if timeout is None else timeout)
        try:
            return client.session(session_id)
        finally:
            client.close()

    return lookup


def identity_record_lookup(timeout: float | None = None) -> AliasLookup:
    """``IdentityClient.show`` for this host's engine: an identity id in, its record out (``kind``, and ``parent`` for a
    delegated identity). Built, used and closed inside each lookup, like :func:`identity_alias_lookup`. *timeout*
    bounds each phase of the read (the client's own default when None; the mail checks pass
    :data:`RECORD_LOOKUP_TIMEOUT_S`)."""

    def lookup(identity: str) -> Mapping[str, Any]:
        from nexus.identity.bind_client import DEFAULT_TIMEOUT_S, IdentityClient  # noqa: PLC0415 -- deferred: MCP/CLI startup cost

        client = IdentityClient.from_config(timeout=DEFAULT_TIMEOUT_S if timeout is None else timeout)
        try:
            return client.show(identity)
        finally:
            client.close()

    return lookup


def identity_from_not_own_message(value: str, own: str) -> str:
    """Refusal for an identity-shaped ``from_address`` that is not the sender's own identity (RDR-253 Step 5, the
    identity counterpart of :func:`from_address_not_own_message`)."""
    mine = own[:64] if own else "none resolved for this server"
    return (
        f"from_address {value[:64]!r} is an identity but not this server's own ({mine}): `from` names the sender, "
        "so an identity there must be the sending seat's own. Put the recipient in `to`; omit from_address to send "
        "as this session"
    )


def validate_from_address(value: str) -> str:
    """A caller-supplied `from_address` override must itself be a session
    id, an identity or an agent id -- a subagent sharing its parent's MCP server would
    otherwise stamp the parent's session id, so it passes its OWN agent
    id here instead."""
    if looks_like_session_id(value) or looks_like_agent_id(value) or looks_like_identity_id(value):
        return value
    raise DirectoryResolutionError(
        f"from_address {value!r} is neither a session id, an identity nor an agent id"
    )


def from_address_not_own_message(value: str, own_ids: list[str]) -> str:
    """Refusal for a session-shaped ``from_address`` that is not one of the
    calling server's own session ids (F3 step 1, nexus-2mv7y, JDR-002).
    Pinned by an equality test."""
    own = ", ".join(i[:64] for i in own_ids)
    return (
        f"from_address {value[:64]!r} is a session id but not this server's own "
        f"({own}): `from` names the sender, so a session id there must be the "
        "sending session's own. The usual slip is putting the recipient's id here; "
        "it belongs in `to`. Omit from_address to send as this session; a subagent "
        "passes its own agent id"
    )


def _own_session_ids(state_dir: Path | None, claude_pid: int | None) -> list[str]:
    """The ids this server may send as: the tuple-watch session marker, then
    the environment tier :func:`resolve_env_session_id` answers with
    (``NX_T1_SESSION_ID``, else ``NX_SESSION_ID``), without duplicates. The
    marker and ``NX_T1_SESSION_ID`` can differ across a ``/clear`` handoff
    (JDR-001), and both are this session's. ``NX_SESSION_ID`` counts only
    when ``NX_T1_SESSION_ID`` is unset, as everywhere else: a ``claude -p``
    child carries its parent's id there and must not send as the parent. A
    non-UUID environment value raises even beside a valid marker, which is
    stricter than the default path (that one returns the marker first):
    fail closed when a ``from_address`` is being checked."""
    from nexus import config as _nx_config  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path
    from nexus.session_marker import _read_session_marker  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path

    sd = state_dir if state_dir is not None else _nx_config.nexus_config_dir()
    pid = claude_pid if claude_pid is not None else find_immediate_claude_pid()
    own: list[str] = []
    for c in ((_read_session_marker(sd, pid) if pid else None) or "", resolve_env_session_id()):
        if c and looks_like_session_id(c) and c not in own:
            own.append(c)
    return own


def _leased_identity() -> str:
    """The identity this process's Claude lease is renewing, or ``""``. A process with no lease (a CLI) never loads one."""
    lease_module = sys.modules.get("nexus.mcp.identity_lease")
    return lease_module.renewed_identity() if lease_module is not None else ""


def _own_identity(state_dir: Path | None, claude_pid: int | None) -> str:
    """This server's identity: the leased token file, else what its lease is renewing, else the token file binding one of
    its session ids, unless that file is so old the identity may have been removed (``board.SENDER_GRACE_S``)."""
    from nexus.identity.board import current_identity_for_session  # noqa: PLC0415 -- deferred: MCP/CLI startup cost
    from nexus.identity.token_header import current  # noqa: PLC0415

    try:
        record = current()
    except Exception:  # noqa: BLE001 -- an unreadable token file is no identity
        record = None
    if record is not None and looks_like_identity_id(str(record.identity)):
        return str(record.identity)
    if os.environ.get("NX_MCP_HOST", "").strip():
        return ""
    if leased := _leased_identity():
        return leased
    try:
        own = _own_session_ids(state_dir, claude_pid)
    except DirectoryResolutionError:
        own = []
    for sid in own:
        if found := current_identity_for_session(sid, state_dir):
            return found
    return ""


def check_from_address_is_own(
    value: str, *, state_dir: Path | None = None, claude_pid: int | None = None,
) -> str:
    """``mailbox_send``'s ``from_address`` check (F3 step 1, nexus-2mv7y).

    The shape check of :func:`validate_from_address` runs first. An agent
    id passes: a subagent shares its parent's server and names itself that
    way. A session id must equal one of this server's own ids, compared as
    UUIDs so case and hyphenation do not matter, and the own id's spelling
    is returned. With no own id resolvable there is nothing to compare and
    it passes, in canonical spelling so a reply's `to` matches: the account-plugin server Claude Desktop and Cowork start,
    and a Claude Code server whose T1 has not published its id yet. The
    tenant is still the only authenticated identity (JDR-002): this stops a
    confused model, not a hostile caller.
    """
    validate_from_address(value)
    if os.environ.get("NX_MCP_HOST", "").strip() and not looks_like_identity_id(value):
        raise DirectoryResolutionError(
            "A standalone MCP session needs its own bound identity as the reply address. "
            "Omit from_address and check tuple_subscriptions.")
    if looks_like_agent_id(value):
        return value
    if looks_like_identity_id(value):
        # Fail closed: an identity names a seat, so with no own identity resolvable there is nothing it may claim.
        mine = _own_identity(state_dir, claude_pid)
        if value == mine:
            return value
        raise DirectoryResolutionError(identity_from_not_own_message(value, mine))
    own = _own_session_ids(state_dir, claude_pid)
    if not own:
        return str(uuid.UUID(value))
    wanted = uuid.UUID(value)
    for o in own:
        if uuid.UUID(o) == wanted:
            return o
    raise DirectoryResolutionError(from_address_not_own_message(value, own))

#: The refusal text for an unresolvable session id INSIDE Claude Code
#: (nexus-zl1jv). There the session id exists but T1 has not published it
#: yet: the startup mint was deferred (the storage service was down), or
#: the tuple-watch marker is missing. Any T1 call retries the mint and
#: writes ``NX_T1_SESSION_ID``. Pinned by an equality test.
NO_SESSION_ID_IN_CLAUDE_CODE_MESSAGE: str = (
    "no resolvable session id: T1 is not up yet in this Claude Code "
    "session, so it has published no session id; make any scratch call or "
    "run `nx doctor --check-t1`, then retry"
)

#: The refusal text for an unresolvable session id OUTSIDE Claude Code
#: (a host that sets neither variable). Pinned by an equality test.
NO_SESSION_ID_OUTSIDE_CLAUDE_CODE_MESSAGE: str = (
    "no resolvable session id: NX_T1_SESSION_ID and NX_SESSION_ID are "
    "unset; set NX_SESSION_ID to a UUID, unique per server, in a "
    "self-configured MCP server entry. The account-plugin server (Claude "
    "Desktop, Cowork) cannot set it; use memory_put to carry notes there"
)


def no_session_id_message() -> str:
    """The ONE refusal for an unresolvable session id (nexus-zl1jv).

    ``mailbox_send`` and ``tuple_subscribe``/``tuple_unsubscribe``/
    ``tuple_subscriptions`` all raise it, so no site spells its own text.
    The wording depends on the host: inside Claude Code the remedy is to
    bring T1 up, outside it is to set ``NX_SESSION_ID``. T1 keeps its own
    message, which names the variables T1 reads.
    """
    from nexus.session import started_by_claude_code  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path

    if started_by_claude_code():
        return NO_SESSION_ID_IN_CLAUDE_CODE_MESSAGE
    return NO_SESSION_ID_OUTSIDE_CLAUDE_CODE_MESSAGE


def invalid_env_session_id_message(value: str) -> str:
    """Refusal for an ``NX_SESSION_ID`` that is not a UUID.

    A peer replies to the sender address, and ``resolve_send``
    reads anything that is not an identity or agent id as a NAME, so a
    non-UUID sender is unreachable.
    """
    return (
        f"NX_SESSION_ID {value[:64]!r} is not a UUID: mail and subscriptions "
        "need a session id shaped like 123e4567-e89b-12d3-a456-426614174000, "
        "because a peer replies to the sender and reads any other shape as a "
        "name. Set NX_SESSION_ID to a UUID, unique per server"
    )


def resolve_env_session_id() -> str:
    """The environment tiers of the tuple tools' session-id chain.

    ``NX_T1_SESSION_ID`` (the MCP lifespan's T1 mint writes it), then
    ``NX_SESSION_ID`` (the one a host with no Claude Code session names;
    T1 resolves it too). Empty string when neither is set. The marker tier
    sits above both and is read by :func:`resolve_default_from`.

    Whichever tier answers gets the same shape check as ``from_address`` (a
    UUID), and a value that fails raises :class:`DirectoryResolutionError`.
    ``NX_T1_SESSION_ID`` is checked too: the T1 mint copies the resolved id
    into it verbatim, so a non-UUID ``NX_SESSION_ID`` reaches this function
    through that tier on any healthy service, not only when the mint was
    deferred. Every other writer of ``NX_T1_SESSION_ID`` (Claude Code's
    session id, ``claude -p`` dispatch's ``uuid4``) writes a UUID.
    """
    value = os.environ.get("NX_T1_SESSION_ID", "").strip() or os.environ.get(
        "NX_SESSION_ID", ""
    ).strip()
    if not value:
        return ""
    if not looks_like_session_id(value):
        raise DirectoryResolutionError(invalid_env_session_id_message(value))
    return value


def resolve_default_from(*, state_dir: Path | None = None, claude_pid: int | None = None) -> str:
    """Default `from` for `mailbox_send` when no `from_address` is given.

    *state_dir*/*claude_pid* default to `nexus.config.nexus_config_dir()`
    and `nexus.session.find_immediate_claude_pid()` respectively -- the
    parameters exist so a caller (tests) can pin both without monkeypatching
    process introspection.
    """
    from nexus import config as _nx_config  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path
    from nexus.session_marker import _read_session_marker  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path

    sd = state_dir if state_dir is not None else _nx_config.nexus_config_dir()
    pid = 0 if os.environ.get("NX_MCP_HOST", "").strip() else (
        claude_pid if claude_pid is not None else find_immediate_claude_pid())
    marker = _read_session_marker(sd, pid) if pid else None
    if marker:
        return marker

    env_id = resolve_env_session_id()
    if env_id:
        return env_id

    raise DirectoryResolutionError(no_session_id_message())


def resolve_default_sender(*, state_dir: Path | None = None, claude_pid: int | None = None) -> str:
    """Default ``from`` of a send (``mailbox_send``, a ``tuple_ack`` reply): this sender's own identity when it is bound,
    else :func:`resolve_default_from`'s session id (RDR-253 Phase 2).

    A session id is not a mail address, so a recipient replying to a session-id ``from`` was refused; an identity is one.
    Legacy clients fall back to a session id when the identity lookup fails. :func:`resolve_default_from`
    itself stays the session reader. Standalone MCP sessions require their own live reply address even during startup."""
    from nexus import config as _nx_config  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415 — deferred: MCP/CLI startup cost, rare path

    sd = state_dir if state_dir is not None else _nx_config.nexus_config_dir()
    if os.environ.get("NX_MCP_HOST", "").strip():
        if sender := _own_identity(sd, None):
            return sender
        raise DirectoryResolutionError(
            "No active MCP session identity. Check tuple_subscriptions for mailbox/i… and retry. "
            "The server binds one on a tool call and takes it up again after a sleep by itself; if none appears, "
            "the Nexus service is not answering, and setup_status says why.")
    pid = claude_pid if claude_pid is not None else find_immediate_claude_pid()
    try:
        identity = _own_identity(sd, pid)
    except Exception:  # noqa: BLE001 -- an unreadable token file or an unreachable index is no identity
        identity = ""
    return identity or resolve_default_from(state_dir=sd, claude_pid=pid)


def default_reply_from(reply: dict[str, Any] | None, sender: Callable[[], str]) -> dict[str, Any] | None:
    """Use the bound sender for mailbox replies. Unbound legacy clients may omit it."""
    if not isinstance(reply, dict) or not str(reply.get("subspace", "")).startswith("mailbox/"):
        return reply
    dims = reply.get("dims")
    if dims is not None and not isinstance(dims, dict):
        return reply
    if dims and dims.get("from"):
        return reply
    try:
        own = sender()
    except DirectoryResolutionError:
        if os.environ.get("NX_MCP_HOST", "").strip():
            raise
        return reply
    return {**reply, "dims": {**(dims or {}), "from": own}}
