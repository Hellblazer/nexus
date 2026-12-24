# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stand-in engines the failure checks point a Nexus client at (RDR-268 Phase 3, nexus-c6t9v).

``StubIdentityEngine`` answers the identity routes and ``tuples/out`` of the real engine, with a token life the caller sets.
It can also hang (take the request and never answer), go down (503) and hold the mail a peer sent, so one engine serves the
lapsed-lease, hung-engine and mail-pending checks. Ports are always 0; nothing here is reachable beyond loopback.
"""
from __future__ import annotations

import hashlib
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

from phase3_lapse import IDENTITY_TOKEN_HEADER, EngineRequest, Issued

#: The engine's answer when a request is held (hang mode): there is no HTTP status, the connection just stays open.
HELD = 0
#: The answer when a mailbox read was paused after its token check (:meth:`StubIdentityEngine.pause_reads`): the read is held
#: until :meth:`StubIdentityEngine.finish_read` runs its final authorization check, as the engine's own read does.
HELD_AUTH = -3
#: Held for ``slow_s`` and then answered 502 (slow502 mode): the shape of a gateway that gives up after the client's deadline.
SLOW_BAD_GATEWAY = -1
#: The owner-only mailbox read of RDR-268 Step 4 (``src/nexus/mcp/mail_peek.py``, engine v0.1.213): exactly this POST route.
PEEK_ROUTE = "/v1/tuples/mailbox_peek"
READ_ROUTE = re.compile(r"/v1/tuples/mailbox_peek$")
#: One window of the answer (``mail_peek.MAX_REFERENCES``).
MAX_REFERENCES = 8
#: The tuple routes the explicit workflow uses. A claim (``in``, ``inp``) marks a row claimed and an ack consumes it; a claimed
#: row stays readable, because the engine's read condition is ``consumed_at IS NULL`` and an ack is the only thing that sets it.
CLAIM_ROUTES = ("/v1/tuples/in", "/v1/tuples/inp")
READ_ONLY_ROUTES = ("/v1/tuples/rd", "/v1/tuples/rdp")
#: The verbs that name a claim id and no subspace: the fence looks the claim's subspace up (``IdentityFence.mailboxClaimById``).
CLAIM_ID_ROUTES = ("/v1/tuples/ack", "/v1/tuples/nack", "/v1/tuples/renew", "/v1/tuples/release")
#: The two identity routes ``AuthFilter`` lets through with an expired or unknown identity token (it is treated as absent there).
IDENTITY_BIND_ROUTE = re.compile(r"/v1/identity/(i[0-9]+)/(bind|renew)")
#: ``IdentityHandler``'s ``bind-ephemeral-thread`` (a Codex thread's ``start`` or ``resume`` of its indexed ephemeral identity:
#: ``IdentityLease._recover_lapse`` and ``_resume_process`` since nexus-5movx) and ``release-thread`` (its ``release`` on
#: eviction). Neither is on AuthFilter's expired-token list.
THREAD_BIND_ROUTE = re.compile(r"/v1/identity/(i[0-9]+)/(bind-ephemeral-thread|release-thread)")
SESSION_ROUTES = ("/v1/sessions/start", "/v1/sessions/close")
#: ``SessionTokenHandler.DEFAULT_TTL_SECONDS``.
SESSION_TTL_SECONDS = 86_400
#: ``IdentityFence.mailboxOwner``: the identity a ``mailbox/<address>`` subspace belongs to.
MAILBOX_SUBSPACE = re.compile(r"mailbox/(i[0-9]+)")
#: ``TupleRepository.DEFAULT_READ_MAX``: the most rows one read returns.
READ_MAX = 300
_EPOCH = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Touch:
    """One request that took, held, handed back or consumed a message (``in``, ``inp``, ``ack``, ``nack``, ``renew``,
    ``release``), as the engine answered it. A read (``rd``, ``rdp``, the mailbox peek) changes nothing and is never a touch."""

    route: str
    at_s: float
    claimant: str | None
    #: The claim the request named (a claim's own id; the claimed row's id on a first claim), so a model call is matched on it.
    claim_id: str | None = None


def _missing_evidence(evidence: Mapping[str, Any] | None, *, process: bool) -> list[str]:
    """The evidence fields a mint or bind lacks (``IdentityRepository.createEphemeral`` and ``acquire``, ``requireProcess``): the
    session always; host, pid and started_at when *process* (a start, resume or takeover, a mint). A clear or fork needs only the
    session, to name the holder it continues."""
    if not isinstance(evidence, Mapping):
        evidence = {}
    missing = [] if _session_named(evidence) else ["session_id"]
    if process:
        missing += [k for k in ("host", "pid", "started_at") if evidence.get(k) is None]
    return missing


def _session_named(evidence: Mapping[str, Any] | None) -> str | None:
    """The session a mint or bind names: its ``session_id``, or the session a Codex thread derives from its ``thread`` id (the
    Codex MCP's bind names the thread, and ``thread_session.thread_session_id`` is the session the product stamps on its sends)."""
    if not isinstance(evidence, Mapping):
        return None
    if isinstance(evidence.get("session_id"), str):
        return evidence["session_id"]
    thread = evidence.get("thread")
    if isinstance(thread, str) and thread:
        from nexus.identity import thread_session  # noqa: PLC0415 -- the product's own thread-to-session rule

        return thread_session.thread_session_id(thread)
    return None


#: The bind events the stand-in serves (``IdentityRepository.BIND_EVENTS``); the holder events fence a stale generation as superseded.
BIND_EVENTS = frozenset({"start", "resume", "takeover", "clear", "fork", "refresh", "end", "release"})
HOLDER_EVENTS = frozenset({"clear", "fork", "refresh", "end"})


def _process_evidence(evidence: Any) -> dict[str, Any] | None:
    """The process evidence a holder was bound with, as the session lookup reports it (``None`` when none was named)."""
    if isinstance(evidence, Mapping) and isinstance(evidence.get("host"), str) and evidence.get("pid") is not None:
        return {k: evidence.get(k) for k in ("host", "pid", "started_at", "proc_start")}
    return None


def _process_key(evidence: Any) -> str | None:
    """The process that holds an identity: host, pid, started_at and proc_start from the evidence (``IdentityEvidence.Process``),
    the session when the evidence names no process."""
    if not isinstance(evidence, Mapping):
        return None
    if isinstance(evidence.get("host"), str) and evidence.get("pid") is not None:
        return "|".join(str(evidence.get(k)) for k in ("host", "pid", "started_at", "proc_start"))
    return _session_named(evidence)


@dataclass
class Mail:
    """One message a peer sent through ``tuples/out``: who to, who from, and whether a claim or an ack took it.

    ``id`` is 64 hex, as every real tuple id is, and ``created_at`` rises with each message, so the peek cursor
    ``(created_at, id)`` orders them. ``state`` is ``pending``, ``claimed`` (a ``tuple_in``) or ``acked``; only ``acked`` is
    ``consumed``, so a read still shows a claimed message.
    """

    id: str
    to: str
    sender: str | None
    body: Any
    at_s: float
    created_at: str = ""
    state: str = "pending"
    claim_id: str | None = None
    claimant: str | None = None
    touches: list[Touch] = field(default_factory=list)

    @property
    def consumed(self) -> bool:
        return self.state == "acked"


def recipient_of(body: Mapping[str, Any] | None) -> str:
    """The identity a ``tuples/out`` body is addressed to: ``keys.to`` of a ``mailbox_send`` (``{"subspace": "mailbox/<addr>",
    "keys": {"to": <addr>}}``), else the tail of the subspace."""
    keys = (body or {}).get("keys")
    to = keys.get("to") if isinstance(keys, Mapping) else None
    if isinstance(to, str) and to:
        return to
    subspace = (body or {}).get("subspace")
    if isinstance(subspace, str) and subspace:
        return subspace.rsplit("/", 1)[-1]
    return ""


def tuple_id(n: int, to: str) -> str:
    """The 64-hex id of the n-th message: a hash, so no check can mistake it for a counter."""
    return hashlib.sha256(f"phase3-mail-{n}-{to}".encode()).hexdigest()


def created_at(n: int) -> str:
    return (_EPOCH + timedelta(seconds=n)).isoformat(timespec="microseconds")


def _after(m: Mail, since: Any) -> bool:
    """Whether ``m`` is past the ``since`` cursor: ``(created_at, id) >`` the cursor's pair. A cursor with only one half is none
    (``TupleHandler.readCursor``)."""
    if not isinstance(since, Mapping) or since.get("created_at") is None or since.get("id") is None:
        return True
    return (m.created_at, m.id) > (since["created_at"], since["id"])


class StubIdentityEngine:
    """A stand-in for the identity and tuple routes of the engine (nexus-c6t9v.3.9 and .3.10).

    The real engine's token life is the constant ``IdentityTokenStore.TTL_SECONDS`` (3600 s) and the client takes the life
    from the engine's answer (``identity_token_expires_in_seconds``), so a stand-in that answers a few seconds makes the real
    ``nx-mcp-codex`` lapse its lease in real time. It answers the session lookup (404), the mint of an ephemeral identity (the
    first is ``identity``, later ones ``i102`` ...), ``bind`` (a fresh token for that identity), ``bind-ephemeral-thread`` and
    ``release-thread`` (the same, behind a thread's preconditions), the show of an identity it minted or a seat it knows, ``renew``, ``tuples/out`` and
    the mailbox read (:data:`READ_ROUTE`), the six consuming verbs, ``rd``/``rdp`` and the two session routes; anything else is a
    404 and is listed in :attr:`unrouted`. Like the engine it answers 401 ``unauthorized`` to a request that carries an expired or
    unknown identity token, except on the identity ``bind`` and ``renew`` routes, where ``AuthFilter`` ignores the token.

    ``mode`` is ``ok``, ``down`` (identity, tuple, session, T1 and version routes answer 503), ``hang`` (the request is recorded, held open
    and never answered; leaving hang mode releases the held requests) or ``slow502`` (held ``slow_s`` seconds, then 502).
    Every request is recorded (:attr:`requests`), every token issued (:attr:`issued`) and every message sent (:attr:`mail`).
    The clock is injected so a test steps it.

    The mailbox read is ``POST /v1/tuples/mailbox_peek`` as ``mail_peek.py`` calls it: it answers exactly
    ``{"messages": [...]}``, at most eight, oldest first, each with exactly ``id``, ``created_at``, ``from`` and
    ``sender_session``, after the ``since`` cursor when the body has one, and only the unacked messages of the token's identity
    (a message a claim holds is still shown: only an ack consumes). A request with no token is 403 and a body key other than
    ``since`` is 400. ``in``, ``inp``, ``ack``, ``nack``, ``renew`` and ``release`` on a mailbox are fenced as ``IdentityFence``
    does. ``GET /version`` answers ``mailbox_peek_supported`` as :attr:`peek_supported` says. ``POST /v1/t1/list`` answers an empty
    entry list for a session id (no route that puts an entry is served, so the other T1 routes are unrouted). Every request that
    took, held, handed back or consumed a message is kept on the message (:attr:`Mail.touches`).

    Not modelled: a parked read or claim (``timeout_s``); lease expiry (a claim's lease never runs out, so a lapsed claim is never
    re-taken and nothing checks ``lease_s`` for required, positive or above the mailbox's 900 s maximum); an ``ack`` reply's row (only its
    refusal for an identity with no record is modelled, as a send's is: 404 ``unknown_identity``, nothing written); the
    ``unleased`` seat; ``nack`` with ``retry_after_s`` or ``dead``; the 409 refusals ``generation_superseded`` and
    ``identity_not_held``; ``bind`` and ``renew`` of an identity ignoring ``expected_generation`` and ``generation``; subspaces
    that no template registers (a send to any subspace is held as mail for the tail of its subspace); the session id of a minted
    session token against the body's (``/v1/t1/list`` takes any); and a send's ``ttl_seconds``, ``delay_s`` and ``nonce``.
    """

    def __init__(self, *, life_s: float, clock: Callable[[], float] = time.monotonic, identity: str = "i101",
                 hold_s: float = 30.0, slow_s: float = 2.5, peers: tuple[str, ...] = ("i999",),
                 data_credential: bool = False) -> None:
        self.life_s = life_s
        #: the caller holds a data credential, not the tenant one: a ``release`` then needs the identity's own live token
        #: (``IdentityFence.requireCaller``). The harness's servers use the tenant credential.
        self.data_credential = data_credential
        self.clock = clock
        self.identity = identity
        self.hold_s = hold_s
        self.slow_s = slow_s
        self.peek_supported = True
        self.requests: list[EngineRequest] = []
        self.issued: list[Issued] = []
        self.mail: list[Mail] = []
        self.unrouted: list[str] = []
        self.sessions: dict[str, int] = {}  # session id -> tokens minted for it and not yet closed
        self._mode = "ok"
        self._mints = 0
        self._session_mints = 0
        self._lock = threading.Lock()
        self._release = threading.Event()
        self._pause_left = 0  # authorized mailbox reads still to be paused after their token check
        self._paused: list[tuple[str | None, Mapping[str, Any]]] = []
        self._paused_evt = threading.Event()
        self._release_auth = threading.Event()
        self._token_gen: dict[str, int] = {}  # token -> the identity's generation when the token was issued (the engine's fence)
        self.finished: list[tuple[str | None, int]] = []  # (token, answer) of each paused read's final check
        self.finished_errors: list[str | None] = []  # the error name of each final check's answer, in order
        self.session_index: dict[str, str] = {}  # session id -> identity, from a mint or bind that named the session
        self._session_gen: dict[str, int] = {}  # session id -> the identity's generation when the session was indexed
        #: identity -> its generation and holder (the process key that minted or last took it): the acquire rule of
        #: ``IdentityRepository.acquire``, so a supersede is another holder taking the identity over.
        self._holders: dict[str, dict[str, Any]] = {}  # identity -> {"generation", "holder" (process key), "state"}
        #: identities the engine has a record of and nobody holds (seats): mail to one is accepted. The live runs send to i999.
        self._seats: set[str] = set(peers)

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        assert value in ("ok", "down", "hang", "slow502"), value
        self._mode = value
        if value in ("hang", "slow502"):
            self._release.clear()
        else:
            self._release.set()

    @property
    def down(self) -> bool:
        return self._mode == "down"

    @down.setter
    def down(self, value: bool) -> None:
        self.mode = "down" if value else "ok"

    # -- the routes, without a socket (a test calls this with a fake clock) ---------------------------------------------

    def handle(self, method: str, path: str, token: str | None, body: Mapping[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        now = self.clock()
        route = path.split("?")[0]
        with self._lock:
            event = (body or {}).get("event") if isinstance(body, Mapping) else None
            self.requests.append(EngineRequest(now, method, path, token, event if isinstance(event, str) else None,
                                               dict(body) if isinstance(body, Mapping) else None))
            if self._mode == "hang":
                return HELD, {}
            if self._mode == "slow502":
                return SLOW_BAD_GATEWAY, {}
            if self._mode == "down" and route.startswith(("/v1/identity", "/v1/tuples", "/v1/sessions", "/v1/t1", "/version")):
                return 503, {"error": "engine_down"}
            if method == "GET" and route == "/version":
                return 200, {"version": "phase3-stand-in", "mailbox_peek_supported": self.peek_supported}
            owner: str | None = None
            if token is not None:
                owner = self._live_owner(token, now)
                if owner is None and not IDENTITY_BIND_ROUTE.fullmatch(route):  # AuthFilter: ignored on bind and renew, a 401 elsewhere
                    return 401, {"error": "unauthorized"}
            if route.startswith("/v1/sessions/"):
                return self._session(method, route, body or {})
            if route == "/v1/t1/list":
                return self._t1_list(method, body or {})
            if route.startswith("/v1/identity/sessions/"):
                return self._session_lookup(method, route)
            if method == "GET" and route == "/v1/identity/bindings":
                return self._bindings(parse_qs(path.partition("?")[2]))
            shown = re.fullmatch(r"/v1/identity/(i[0-9]+)", route)
            if method == "GET" and shown:
                return self._show(shown[1])
            bound = IDENTITY_BIND_ROUTE.fullmatch(route)
            if method == "POST" and route == "/v1/identity":
                self._mints += 1
                named = body.get("bind") if isinstance(body, Mapping) else None
                evidence = named if isinstance(named, Mapping) else body
                if missing := _missing_evidence(evidence, process=True):
                    return 400, {"error": "missing_evidence", "message": f"a mint needs {', '.join(missing)}"}
                identity = self.identity if self._mints == 1 else f"i{100 + self._mints}"
                self._holders[identity] = {"generation": 1, "holder": _process_key(evidence), "state": "live",
                                           "evidence": _process_evidence(evidence)}
                made = self._view(now, identity)
                self._index_session(made["id"], _session_named(evidence))
                return 200, made
            if method == "POST" and bound:
                if bound[2] != "bind":
                    return 200, {"ok": True}
                return self._bind(now, bound[1], body or {}, owner=owner, token=token)
            if method == "POST" and (thread_bound := THREAD_BIND_ROUTE.fullmatch(route)):
                return self._bind_ephemeral_thread(now, thread_bound[1], body or {}, thread_bound[2], owner, token)
            if method == "POST" and route == "/v1/tuples/out":
                return self._unknown_target(body) or (200, self._store(now, owner, body))
            if method == "POST" and READ_ROUTE.fullmatch(route):
                if self._pause_left and owner is not None:  # held after its token check, for the final check (finish_read)
                    self._pause_left -= 1
                    self._paused.append((token, dict(body or {})))
                    self._paused_evt.set()
                    return HELD_AUTH, {}
                return self._token_fence(token, owner) or self._peek(owner, body or {})
            if method == "POST" and route in READ_ONLY_ROUTES + CLAIM_ROUTES + CLAIM_ID_ROUTES:
                return self._token_fence(token, owner) or self._tuple_verb(now, route, owner, body or {})
            self.unrouted.append(f"{method} {route}")
            return 404, {"error": "unrouted"}

    def _index_session(self, identity: str, session: Any) -> None:
        """Index *session* to *identity* at its current generation, and record it as the holder's session (the engine's
        ``holder_session_id``): every caller has just made the process that names it the holder."""
        named = session if isinstance(session, str) and session.strip() else None
        if identity in self._holders:
            self._holders[identity]["session"] = named
        if named is not None:
            self.session_index[named] = identity
            self._session_gen[named] = self._holders.get(identity, {}).get("generation", 1)

    def _bind_ephemeral_thread(self, now: float, identity: str, body: Mapping[str, Any],
                               route: str = "bind-ephemeral-thread", owner: str | None = None,
                               token: str | None = None) -> tuple[int, dict[str, Any]]:
        """``POST /v1/identity/<id>/bind-ephemeral-thread`` (event ``start`` or ``resume``) and ``release-thread`` (event
        ``release``, the lease's eviction): ``IdentityHandler`` refuses another event with 400 ``bad_event``, then both are
        :meth:`_bind` with ``expectedKind`` ``ephemeral``."""
        allowed = ("release",) if route == "release-thread" else ("start", "resume")
        if body.get("event") not in allowed:
            return 400, {"error": "bad_event", "message": "expected release" if route == "release-thread" else "expected start or resume"}
        return self._bind(now, identity, body, expected_kind="ephemeral", owner=owner, token=token)

    def _bind(self, now: float, identity: str, body: Mapping[str, Any], *, expected_kind: str | None = None,
              owner: str | None = None, token: str | None = None) -> tuple[int, dict[str, Any]]:
        """``IdentityRepository.bind`` for the events this stand-in serves, in the engine's order. An ``event`` the engine knows
        and an ``expected_generation`` come first (400 ``bad_event``, ``missing_generation``); then the record (404
        ``unknown_identity``; no creation here); then the generation (a stale one is ``generation_superseded`` for a holder event
        that is behind, else ``generation_conflict``); then *expected_kind* and, for ``ephemeral``, the thread preconditions
        (409 ``binding_changed`` unless the evidence names a session, the identity is unheld or live/lapsed and held by that
        session, and the session index names this identity at this generation: ``requireIndex``); then each event's own
        evidence (400 ``missing_evidence``). A seat the stand-in knows (:meth:`know`) is a record at generation 0 for a thread
        bind; a plain bind of a seat is not modelled (404).

        The holder is the process named by the evidence; the same process is ``sameProcess``'s (host, pid and started_at, no
        proc_start), and a ``holder_gone`` verdict must name the holder with its proc_start too (``sameAs``).
        ``start`` and ``resume`` by the holder process are no-ops; by another process while held are ``held``, unless the evidence
        carries a ``holder_gone`` verdict naming the holder, which takes the seat at a new generation. ``clear`` and ``fork`` keep
        the holder and move its session and the session index to the body's session (``keep``). ``end`` frees the holder, and
        is a no-op on an identity already ended. ``release`` of an ephemeral identity is ``releaseEphemeral``: the process
        evidence is required, an unheld one is a no-op, another host is 403 ``other_host``, another process 409 ``held``.
        Under :attr:`data_credential` the handler first asks for the caller's own live token (``requireCaller``): none is
        403 ``identity_token_required``, one behind its identity's generation 409 ``generation_superseded``, one whose
        identity is not held 409 ``identity_not_held``, one naming another identity 403 ``not_owner``. An ``end`` or
        ``release`` answers the view with no token (``TOKEN_EVENTS`` has neither), and records none in :attr:`issued`."""
        event = body.get("event")
        if event not in BIND_EVENTS:
            return 400, {"error": "bad_event", "message": f"event must be one of {sorted(BIND_EVENTS)}"}
        if event == "release" and self.data_credential:  # the handler's releaser (requireCaller), before the bind
            if owner is None:
                return 403, {"error": "identity_token_required", "identity": identity,
                             "message": "a data-credential release needs the identity token of the session that holds it"}
            if fenced := self._token_fence(token, owner):
                return fenced
            if owner != identity:
                return 403, {"error": "not_owner", "message": f"the identity token names {owner}, not {identity}",
                             "identity": identity, "token_identity": owner}
        expected = body.get("expected_generation")
        if expected is None:
            return 400, {"error": "missing_generation", "message": "expected_generation is required"}
        rec = self._holders.get(identity)
        kind = "ephemeral"
        if rec is None and expected_kind is not None and identity in self._seats:
            rec, kind = {"generation": 0, "state": "unheld", "holder": None, "session": None}, "seat"
        if rec is None:
            return 404, {"error": "unknown_identity", "message": f"no identity {identity}", "identity": identity}
        if expected != rec["generation"]:
            if event in HOLDER_EVENTS and expected < rec["generation"]:
                return 409, {"error": "generation_superseded", "message": f"{identity} is at generation {rec['generation']}"}
            return 409, {"error": "generation_conflict", "message": f"{identity} is at generation {rec['generation']}"}
        held = rec.get("state", "live") in ("live", "lapsed") and rec["holder"] is not None
        if expected_kind is not None and kind != expected_kind:
            return 409, {"error": "binding_changed", "message": "the thread no longer holds this binding"}
        if expected_kind == "ephemeral":
            session = body.get("session_id")
            if (not isinstance(session, str) or not session
                    or (rec.get("state", "live") != "unheld" and (not held or rec.get("session") != session))
                    or self.session_index.get(session) != identity or self._session_gen.get(session) != expected):
                return 409, {"error": "binding_changed", "message": "the thread no longer holds this binding"}
        key = _process_key(body)
        if event in ("start", "resume", "takeover"):
            if missing := _missing_evidence(body, process=True):
                return 400, {"error": "missing_evidence", "message": f"{event} needs {', '.join(missing)}"}
            gone = body.get("holder_gone")
            if isinstance(gone, Mapping) and gone and held:
                if _process_key(gone) != rec["holder"]:
                    return 409, {"error": "holder_mismatch", "message": f"{identity} is held by another process than the verdict names"}
                rec.update(generation=rec["generation"] + 1, holder=key, state="live", evidence=_process_evidence(body))
            elif held and self._same_process(rec, body):
                # the same process (sameProcess): a resume or a take-over of what it already holds, no new generation
                rec.update(holder=key, evidence=_process_evidence(body))
            elif held and event != "takeover":
                return 409, {"error": "held", "message": f"{identity} is held by another process", "holder": rec.get("evidence")}
            else:
                rec.update(generation=rec["generation"] + 1, holder=key, state="live", evidence=_process_evidence(body))
            self._index_session(identity, _session_named(body))
        elif event in ("clear", "fork", "refresh"):
            if not held:
                return 409, {"error": "identity_not_held", "message": f"{identity} is not held: no process holds it"}
            if event != "refresh" and (missing := _missing_evidence(body, process=False)):
                return 400, {"error": "missing_evidence", "message": f"{event} needs {', '.join(missing)}"}
            if key != rec["holder"]:
                return 409, {"error": "holder_mismatch", "message": f"the evidence does not name the holder of {identity}"}
            if event != "refresh":
                self._index_session(identity, _session_named(body))  # keep: holder_session_id and the index follow the body
        elif event == "end":
            if rec.get("state") == "ended":
                return 200, self._tokenless_view(identity, event, noop=True)
            if not held:
                return 409, {"error": "identity_not_held", "message": f"{identity} is not held: nothing to end"}
            rec.update(state="ended", holder=None, evidence=None)
            return 200, self._tokenless_view(identity, event, noop=False)
        else:  # release of an ephemeral identity (every identity this stand-in mints): releaseEphemeral
            if missing := [k for k in ("host", "pid", "started_at") if body.get(k) is None]:
                return 400, {"error": "missing_evidence", "message": f"release needs {', '.join(missing)}"}
            if held:
                holder_host = (rec.get("evidence") or {}).get("host")
                if holder_host != body.get("host"):
                    return 403, {"error": "other_host", "message": f"an ephemeral identity is released only from the host that holds it, {holder_host}"}
                if not self._same_process(rec, body):
                    return 409, {"error": "held", "message": f"{identity} is held by another process", "holder": rec.get("evidence")}
                rec.update(state="unheld", holder=None, evidence=None)
                return 200, self._tokenless_view(identity, event, noop=False)
            return 200, self._tokenless_view(identity, event, noop=True)
        return 200, self._view(now, identity)

    @staticmethod
    def _same_process(rec: Mapping[str, Any], body: Mapping[str, Any]) -> bool:
        """``IdentityRepository.sameProcess``: the holder's host, pid and started_at equal the evidence's; proc_start is not
        compared. A holder another process took over (:meth:`supersede`) is nobody's same process."""
        held = rec.get("evidence")
        if not isinstance(held, Mapping) or rec.get("holder") != _process_key(held):
            return False
        if any(body.get(k) is None for k in ("host", "pid", "started_at")):
            return False
        return all(str(held.get(k)) == str(body.get(k)) for k in ("host", "pid", "started_at"))

    def _tokenless_view(self, identity: str, event: str, *, noop: bool) -> dict[str, Any]:
        """The answer to an ``end`` or ``release``: the identity's view, its ``event`` and ``noop``, and no token."""
        rec = self._holders.get(identity, {"generation": 1, "state": "live"})
        return {"id": identity, "generation": rec["generation"], "state": rec.get("state", "live"), "kind": "ephemeral",
                "event": event, "noop": noop}

    def _session_lookup(self, method: str, route: str) -> tuple[int, dict[str, Any]]:
        """``GET /v1/identity/sessions/<id>``: the identity a mint or bind named that session for (``lookupSession``); 404 otherwise."""
        session = route.rsplit("/", 1)[-1]
        if method != "GET" or "/" in session:
            return 404, {"error": "not found"}
        identity = self.session_index.get(session)
        if identity is None:
            return 404, {"error": "unknown_session", "message": f"no identity has held session {session}"}
        rec = self._holders.get(identity, {"generation": 1, "state": "live", "holder": None})
        state = rec.get("state", "live")
        liveness = "live" if state == "live" and rec["holder"] is not None else ("ended" if state == "ended" else "unheld")
        return 200, {"session_id": session, "identity": identity, "generation": self._session_gen.get(session, rec["generation"]),
                     "current_generation": rec["generation"], "kind": "ephemeral", "state": state, "liveness": liveness,
                     "holder": rec.get("evidence")}

    def _bindings(self, query: Mapping[str, list[str]]) -> tuple[int, dict[str, Any]]:
        """``GET /v1/identity/bindings?host=&pid=``: the live identities whose stored holder is on *host* (and *pid*), each with
        its ``holder``, as ``bindings_by_host`` reads them."""
        host = (query.get("host") or [None])[0]
        pid = (query.get("pid") or [None])[0]
        rows = []
        for identity, rec in self._holders.items():
            evidence = rec.get("evidence")
            if rec.get("state", "live") != "live" or not isinstance(evidence, Mapping):
                continue
            if host is not None and evidence.get("host") != host:
                continue
            if pid is not None and str(evidence.get("pid")) != pid:
                continue
            rows.append(self._show(identity)[1])
        return 200, {"bindings": rows}

    def _show(self, identity: str) -> tuple[int, dict[str, Any]]:
        """``GET /v1/identity/<id>``. The engine answers it and the mail fence (:meth:`_unknown_target`) from one record
        table, so a seat the fence takes mail for is shown too: kind ``seat``, generation 0, ``unheld``, as
        ``IdentityRepository.insertRecord`` writes one. The product's send check reads this route (nexus-6n1kh)."""
        if identity not in {i.identity for i in self.issued}:
            if identity in self._seats and identity not in self._holders:
                return 200, {"id": identity, "kind": "seat", "state": "unheld", "generation": 0, "holder": None}
            return 404, {"error": "unknown_identity", "message": f"no identity {identity}", "identity": identity}
        rec = self._holders.get(identity, {"generation": 1, "state": "live", "holder": None, "evidence": None})
        return 200, {"id": identity, "kind": "ephemeral", "state": rec.get("state", "live"), "generation": rec["generation"],
                     "holder": rec.get("evidence")}

    def _live_owner(self, token: str, now: float) -> str | None:
        """The identity a token names while it is unexpired and its binding is not superseded; ``None`` otherwise."""
        known = next((i for i in self.issued if i.token == token), None)
        if known is None or now >= known.expires_at_s:  # AuthFilter: only expiry and an unknown token are a 401
            return None
        return known.identity

    def _token_fence(self, token: str | None, owner: str | None) -> tuple[int, dict[str, Any]] | None:
        """``IdentityFence.owner`` for a token that passed its token check: a token issued at another generation is
        ``generation_superseded``; an identity that ended or was released is ``identity_not_held``. ``None`` when it may proceed."""
        if owner is None or token is None:
            return None
        rec = self._holders.get(owner, {})
        if self._token_gen.get(token) != rec.get("generation", 1):
            return 409, {"error": "generation_superseded", "identity": owner,
                         "message": f"{owner} is at generation {rec.get('generation', 1)}; this token is for {self._token_gen.get(token)}"}
        if rec.get("state", "live") != "live":
            return 409, {"error": "identity_not_held", "identity": owner, "message": f"{owner} is {rec.get('state')}: no process holds it"}
        return None

    def pause_reads(self, count: int = 1) -> None:
        """Hold the next ``count`` mailbox reads that pass their token check, after it and before the final check. A held read
        answers :data:`HELD_AUTH`; the caller then runs :meth:`finish_read` once the binding is superseded or not."""
        with self._lock:
            self._pause_left = count
            self._paused_evt.clear()
            self._release_auth.clear()

    def pause_reads_left(self) -> int:
        with self._lock:
            return self._pause_left

    def paused_reads(self) -> int:
        with self._lock:
            return len(self._paused)

    def wait_paused(self, seconds: float) -> bool:
        """Whether a read has been held after its token check within ``seconds``."""
        return self._paused_evt.wait(seconds)

    def supersede(self, identity: str) -> int:
        """Supersede the binding of ``identity``: every token it was given stops working now, and a bind mints a new one. Returns how
        many tokens were superseded."""
        with self._lock:
            tokens = {i.token for i in self.issued if i.identity == identity}
            if identity in self._holders:  # another holder takes the identity over: a new generation, held by that holder
                self._holders[identity]["generation"] += 1
                self._holders[identity]["holder"] = f"superseded:{identity}"
            return len(tokens)

    def end_identity(self, identity: str) -> None:
        """The identity's seat is ended (a clean ``end`` by its holder): no process holds it, so its tokens fence nothing."""
        with self._lock:
            self._holders[identity].update(state="ended", holder=None, evidence=None)

    def release_identity(self, identity: str) -> None:
        """The identity's holder let go (``release``): unheld, the generation unchanged."""
        with self._lock:
            self._holders[identity].update(state="unheld", holder=None, evidence=None)

    def finish_read(self, token: str | None, body: Mapping[str, Any] | None) -> tuple[int, dict[str, Any]]:
        """The final authorization check of a mailbox read that was held after its token check: a token that is still live answers
        the rows of its identity; a superseded or expired token answers 401 and no rows."""
        with self._lock:
            owner = self._live_owner(token, self.clock()) if token is not None else None
            answer = (401, {"error": "unauthorized"}) if owner is None else (
                self._token_fence(token, owner) or self._peek(owner, dict(body or {})))
            self.finished.append((token, answer[0]))
            self.finished_errors.append(answer[1].get("error") if isinstance(answer[1], Mapping) else None)
            return answer

    def release_read(self) -> None:
        """Let a read held by the socket handler continue to its final check."""
        self._release_auth.set()

    def know(self, identity: str) -> None:
        """An identity the engine has a record of and nobody holds (a seat nobody has bound): mail to it is accepted."""
        with self._lock:
            self._seats.add(identity)

    def _unknown_target(self, body: Mapping[str, Any] | None) -> tuple[int, dict[str, Any]] | None:
        """``IdentityFence.mailboxTarget``: a write to ``mailbox/i<digits>`` for an identity this engine never minted is 404
        ``unknown_identity`` and stores nothing; by absence only (an ended or unbound identity is a record), and any other
        subspace or address passes. The same check serves a send, a send with ``mode`` and an ``ack`` reply."""
        subspace = (body or {}).get("subspace")
        match = MAILBOX_SUBSPACE.fullmatch(subspace) if isinstance(subspace, str) else None
        if match is None:
            return None
        identity = match.group(1)
        if identity in self._seats or identity in self._holders or any(i.identity == identity for i in self.issued):
            return None
        return 404, {"error": "unknown_identity", "message": f"no identity {identity}: nothing was written to its mailbox",
                     "identity": identity}

    def _store(self, now: float, owner: str | None, body: Mapping[str, Any] | None) -> dict[str, Any]:
        to = recipient_of(body)
        ident = tuple_id(len(self.mail) + 1, to)
        self.mail.append(Mail(ident, to, owner, body, now, created_at(len(self.mail) + 1)))
        return {"id": ident}

    def _session(self, method: str, route: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """``SessionTokenHandler``: ``start`` mints a per-session token (answers ``session_token``, ``session_id`` and
        ``expires_in_seconds``), ``close`` deletes the session's tokens and answers how many it deleted."""
        if method != "POST":
            return 405, {"error": "method not allowed"}
        if route not in SESSION_ROUTES:
            return 404, {"error": "not found"}
        session = body.get("session_id")
        if not isinstance(session, str) or not session.strip():
            return 400, {"error": "missing required string field: session_id"}
        if route == "/v1/sessions/close":
            return 200, {"closed": self.sessions.pop(session, 0)}
        ttl = body.get("ttl_seconds", SESSION_TTL_SECONDS)
        if isinstance(ttl, bool) or not isinstance(ttl, int | float):
            return 400, {"error": "field must be a number: ttl_seconds"}
        self.sessions[session] = self.sessions.get(session, 0) + 1
        self._session_mints += 1
        return 200, {"session_token": f"stand-in-session-{self._session_mints}", "session_id": session, "expires_in_seconds": int(ttl)}

    def _window(self, owner: str | None, body: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """The unconsumed messages of ``owner`` after the ``since`` cursor, oldest first, at most one window."""
        rows = [m for m in self.mail if m.to == owner and not m.consumed and _after(m, (body or {}).get("since"))]
        return [{"id": m.id, "created_at": m.created_at, "from": m.sender, "sender_session": self._session_of(m.sender)}
                for m in rows[:MAX_REFERENCES]]

    def _session_of(self, identity: str | None) -> str | None:
        """The session the engine last saw ``identity`` bound under (the writer's stamp on a reference), or None."""
        held = [s for s, i in self.session_index.items() if i == identity]
        return held[-1] if held else None

    def _peek(self, owner: str | None, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """``TupleHandler.handleMailboxPeek``: the body may carry only ``since`` (a 400 before anything else), the mailbox is the
        token's own, and a request with no token is refused (``IdentityFence.requireMailboxReader``)."""
        for key in body:
            if key != "since":
                return 400, {"error": f"mailbox_peek reads the caller's own mailbox and takes only 'since', not '{key}'"}
        if owner is None:
            return 403, {"error": "identity_token_required", "message": "reading a mailbox needs the identity token of its owner"}
        return 200, {"messages": self._window(owner, body)}

    def _row(self, m: Mail) -> dict[str, Any]:
        sent = m.body if isinstance(m.body, Mapping) else {}
        return {"id": m.id, "subspace": f"mailbox/{m.to}", "keys": {"to": m.to}, "created_at": m.created_at, "body": sent.get("body"),
                "dims": {"from": m.sender}, "claim_state": "claimed" if m.state == "claimed" else None, "claimant": m.claimant}

    def _selected(self, body: Mapping[str, Any]) -> list[Mail]:
        """The unconsumed mailbox rows the request's subspace, key pattern and ``since`` select, whoever asks: the client sends ``rd``
        with no identity token (``token_header.is_fenced`` fences only the claim, ack and mailbox verbs), so the engine's ``rd`` has no
        owner. A claimed row is selected too: ``TupleRepository.readCondition`` excludes only a consumed (acked) or expired row."""
        subspace = str(body.get("subspace", ""))
        pattern = body.get("keys_pattern")
        pattern = pattern if isinstance(pattern, Mapping) else {}
        return [m for m in self.mail if subspace == f"mailbox/{m.to}" and not m.consumed and _after(m, body.get("since"))
                and all(k == "to" and v == m.to for k, v in pattern.items())]  # a row's only key is ``to``

    def _fence(self, owner: str | None, address: str) -> tuple[int, dict[str, Any]] | None:
        """``IdentityFence.owner`` for the mailbox of ``address``: no such identity is 404, no token 403 ``identity_token_required``
        (the ``unleased`` exception is not modelled: every identity this engine mints is leased), another identity's token 403
        ``not_owner``. ``None`` when the caller is the owner."""
        if address not in {i.identity for i in self.issued}:
            return 404, {"error": "unknown_identity", "message": f"no identity {address}", "identity": address}
        if owner is None:
            return 403, {"error": "identity_token_required", "message": f"a write to the state of {address} needs an identity token",
                         "identity": address}
        if owner != address:
            return 403, {"error": "not_owner", "message": f"the identity token names {owner}, not the owner {address}",
                         "identity": address, "token_identity": owner}
        return None

    def _t1_list(self, method: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """``ScratchHandler.handleList``: ``POST /v1/t1/list`` with a ``session_id`` answers ``{"entries": [...]}``. No route that
        puts an entry is served, so a session has none and the list is empty; ``put``, ``get``, ``search`` and the rest are unrouted."""
        if method != "POST":
            return 405, {"error": "method not allowed"}
        session = body.get("session_id")
        if session is None or not str(session).strip():  # the engine's requireString is on toString(), so a number passes
            return 400, {"error": "missing required field: session_id"}
        return 200, {"entries": []}

    @staticmethod
    def _whole_seconds(value: Any) -> bool:
        """``TupleHandler.requireWholeSeconds``: an integer, or a number with no fraction; not a string, a bool or a fraction."""
        return not isinstance(value, bool) and isinstance(value, (int, float)) and float(value) == int(value)

    @staticmethod
    def _required(body: Mapping[str, Any], *fields: str) -> tuple[int, dict[str, Any]] | None:
        """``TupleHandler.requireString``: each field must be a non-blank string, or the answer is 400 ``<field> required``."""
        for name in fields:
            value = body.get(name)
            if not isinstance(value, str) or not value.strip():
                return 400, {"error": f"{name} required"}
        return None

    def _touch(self, mail: Mail, now: float, route: str, claimant: str | None) -> None:
        mail.touches.append(Touch(route, now, claimant, mail.claim_id))

    def _claim(self, now: float, route: str, owner: str | None, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """``TupleHandler.handleIn``/``handleInp`` and ``TupleRepository.claimOnce``, in the engine's order: the subspace and the
        claimant are required, the fence runs, a pattern without the pinned key ``to`` is a 400 SchemaViolation, and the same
        claimant (its lease is live: none runs out here) gets its own claim back before any new row is taken."""
        if refused := self._required(body, "subspace", "claimant"):
            return refused
        address = MAILBOX_SUBSPACE.fullmatch(str(body["subspace"]))
        if address and (refused := self._fence(owner, address[1])):
            return refused
        pattern = body.get("keys_pattern")
        pinned = pattern.get("to") if isinstance(pattern, Mapping) else None
        if pinned is None or not str(pinned).strip():
            return 400, {"error": "SchemaViolation", "detail": "field 'to': missing pinned key for in/inp match"}
        claimant = str(body["claimant"])
        rows = self._selected(body)
        mine = next((m for m in rows if m.state == "claimed" and m.claimant == claimant), None)
        taken = mine or next((m for m in rows if m.state == "pending"), None)
        if taken is None:
            return 200, {"tuple": None, "claim_id": None}
        if mine is None:
            taken.state, taken.claim_id, taken.claimant = "claimed", f"claim-{taken.id[:12]}", claimant
        self._touch(taken, now, route, claimant)
        return 200, {"tuple": self._row(taken), "claim_id": taken.claim_id}

    def _tuple_verb(self, now: float, route: str, owner: str | None, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """The engine's tuple wire (``TupleHandler``): ``rd`` answers ``{"tuples": [...]}`` (a descending read also echoes ``order``
        and ``limit``, the limit the read ran with), ``in`` answers ``{"tuple": row | null, "claim_id": id | null}``, ``ack`` answers
        ``{"acked": true, "reply_id": null}``. ``timeout_s`` (a parked read or claim) is not modelled: every read answers at once."""
        if route in READ_ONLY_ROUTES:
            limit = min(max(1, int(body.get("n") or 1)), READ_MAX)
            rows = self._selected(body)
            desc = body.get("order") == "desc"
            if desc:
                rows = rows[::-1]
            return 200, {"tuples": [self._row(m) for m in rows[:limit]], **({"order": "desc", "limit": limit} if desc else {})}
        if route in CLAIM_ROUTES:
            return self._claim(now, route, owner, body)
        # ack, nack, renew and release name a claim id. ack reads the claim id and the claimant before the fence; the others read the
        # claim id for the fence and the claimant after it (renew then reads lease_s), as the handlers do.
        if refused := self._required(body, "claim_id", *(("claimant",) if route.endswith("/ack") else ())):
            return refused
        claim_id = str(body["claim_id"])
        live = next((m for m in self.mail if m.state == "claimed" and m.claim_id == claim_id), None)
        if live is not None and MAILBOX_SUBSPACE.fullmatch(f"mailbox/{live.to}") and (refused := self._fence(owner, live.to)):
            return refused  # a claim that is no longer live has no subspace to fence; only an identity's mailbox is fenced
        if refused := self._required(body, "claimant"):
            return refused
        if route == "/v1/tuples/ack" and isinstance(body.get("reply"), Mapping):
            if refused := self._unknown_target(body["reply"]):  # ``IdentityFence.mailboxTarget``, before the ack consumes anything
                return refused
        if route.endswith("/renew") and body.get("lease_s") is None:
            return 400, {"error": "lease_s required"}
        if live is None:
            return 404, {"error": "ClaimNotFound", "detail": f"no live claim with id '{claim_id}'"}
        if live.claimant != body.get("claimant"):
            return 403, {"error": "ClaimOwnership", "detail": f"claim '{claim_id}' is not held by claimant '{body.get('claimant')}'"}
        if route.endswith("/renew") and not self._whole_seconds(body["lease_s"]):  # ``requireWholeSeconds``
            return 400, {"error": "lease_s must be a whole number of seconds"}
        self._touch(live, now, route, live.claimant)
        if route == "/v1/tuples/ack":
            live.state = "acked"
            return 200, {"acked": True, "reply_id": None}
        if route == "/v1/tuples/renew":  # no lease runs out in this stand-in; the answer is a deadline, from the injected clock
            return 200, {"lease_until": (_EPOCH + timedelta(seconds=now + int(body["lease_s"]))).isoformat(timespec="microseconds")}
        live.state, live.claim_id, live.claimant = "pending", None, None  # nack and release hand the message back
        return 200, {"nacked": True} if route == "/v1/tuples/nack" else {"released": True}

    def _view(self, now: float, identity: str) -> dict[str, Any]:
        token = f"tok-{len(self.issued) + 1}"
        self.issued.append(Issued(token, identity, now, now + self.life_s))
        rec = self._holders.get(identity, {"generation": 1, "state": "live"})
        self._token_gen[token] = rec["generation"]
        return {"id": identity, "generation": rec["generation"], "state": rec.get("state", "live"), "kind": "ephemeral", "identity_token": token,
                "identity_token_expires_in_seconds": self.life_s}

    def latest_expiry(self) -> float | None:
        with self._lock:
            return max((i.expires_at_s for i in self.issued), default=None)

    def pending(self, to: str) -> list[Mail]:
        """The harness's own view: messages to ``to`` that nothing has claimed or acked. A read still shows a claimed message; this
        list does not, so an assertion that a peek took nothing is ``mail in pending``."""
        with self._lock:
            return [m for m in self.mail if m.to == to and m.state == "pending"]

    def touches_since(self, since_s: float = 0.0) -> list[tuple[str, Touch]]:
        """Every request at or after ``since_s`` that took, held, handed back or consumed a message, as ``(message id, touch)``, oldest
        first: what the engine saw that changed a message (a read changes none, so none is here)."""
        with self._lock:
            return sorted(((m.id, t) for m in self.mail for t in m.touches if t.at_s >= since_s), key=lambda pair: pair[1].at_s)

    def unrouted_since(self, count: int) -> list[str]:
        """The routes the stand-in did not serve after the first ``count`` (take ``len(engine.unrouted)`` before a window)."""
        with self._lock:
            return list(self.unrouted[count:])

    def deliver(self, to: str, sender: str, body: str) -> str:
        """A message from ``sender`` put straight into ``to``'s mailbox, with no tool (the harness's own seed); returns its id."""
        with self._lock:
            return self._store(self.clock(), sender, {"subspace": f"mailbox/{to}", "keys": {"to": to}, "body": body})["id"]

    def token_identity(self, token: str | None) -> str | None:
        with self._lock:
            return next((i.identity for i in self.issued if i.token == token), None)

    def peeks_since(self, since_s: float) -> list[EngineRequest]:
        """The mailbox reads that arrived at or after ``since_s``."""
        with self._lock:
            return [r for r in self.requests if r.at_s >= since_s and r.method == "POST" and r.path.split("?")[0] == PEEK_ROUTE]

    def attempts_since(self, since_s: float, until_s: float | None = None) -> list[EngineRequest]:
        """The requests that arrived at or after ``since_s`` (and before ``until_s``): connections the engine was asked on."""
        with self._lock:
            return [r for r in self.requests if r.at_s >= since_s and (until_s is None or r.at_s < until_s)]

    # -- the socket ----------------------------------------------------------------------------------------------------

    def __enter__(self) -> StubIdentityEngine:
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length)) if length else {}
                except ValueError:
                    body = {}
                code, out = engine.handle(self.command, self.path, self.headers.get(IDENTITY_TOKEN_HEADER), body)
                if code == HELD:
                    engine._release.wait(engine.hold_s)
                    self.close_connection = True
                    return
                if code == HELD_AUTH:
                    engine._release_auth.wait(engine.hold_s)
                    code, out = engine.finish_read(self.headers.get(IDENTITY_TOKEN_HEADER), body)
                if code == SLOW_BAD_GATEWAY:
                    engine._release.wait(engine.slow_s)
                    code, out = 502, {"error": "bad_gateway"}
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._release.set()
        self._release_auth.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


class SilentListener:
    """A local TCP port that accepts connections and never answers: a hung engine at the socket level. Port 0.

    ``accepted`` holds the clock time of every connection, so a check can show the client reached it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.accepted: list[float] = []

    def __enter__(self) -> SilentListener:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port: int = self.sock.getsockname()[1]
        self._conns: list[socket.socket] = []
        self._stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def _accept(self) -> None:
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
                self._conns.append(conn)
                self.accepted.append(self.clock())
            except (TimeoutError, OSError):
                continue

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        for conn in self._conns:
            conn.close()
        self.sock.close()


def closed_port() -> int:
    """A port with nothing listening: a refused engine."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def engine_env(state: str, port: int | None = None) -> dict[str, str]:
    """Environment that points a Nexus client at a stand-in engine on loopback. ``none`` leaves the endpoint unresolvable."""
    if state == "none":
        return {}
    return {"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(port), "NX_SERVICE_TOKEN": "phase3-unused",
            "NX_STORAGE_BACKEND": "service"}


def loopback_why(port: int) -> str:
    """The reason string for ``NX_ALLOW_PROD_WRITE``: a dev-checkout server refuses writes unless the caller says why they are
    safe. Only :func:`allow_write_env` builds it, and only for a stand-in this run started."""
    return f"phase3 stand-in engine on 127.0.0.1:{port}, started by this run"


def allow_write_env(engine: StubIdentityEngine | SilentListener) -> dict[str, str]:
    """``NX_ALLOW_PROD_WRITE`` for an endpoint that is a harness-started loopback stand-in, and no other. The argument's type is
    the guarantee: the stand-ins bind 127.0.0.1 on port 0 themselves, and a caller cannot name a port it did not start."""
    if not isinstance(engine, (StubIdentityEngine, SilentListener)) or not getattr(engine, "port", 0):
        raise TypeError("NX_ALLOW_PROD_WRITE is only set for a running harness stand-in engine")
    return {"NX_ALLOW_PROD_WRITE": loopback_why(engine.port)}
