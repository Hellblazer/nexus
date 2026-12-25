# SPDX-License-Identifier: AGPL-3.0-or-later
"""``mailbox_peek``: the prompt-time look at this thread's own mail (RDR-268 Step 4, nexus-c6t9v.1.9).

The tool takes no arguments (a call that passes one is refused, :func:`refuse_arguments`) and returns one bounded text, the Codex ``UserPromptSubmit`` hook response
``{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": <text>}}``, or empty text when there is
nothing to say (no mail, an engine already reported too old). The text holds fixed
sentences, one ``Nexus mailbox reference <64 hex>`` line per pending message with a sender label, and nothing a sender
wrote: a message body never reaches automatic context, because a fork inherits earlier hook output. The model reads,
claims and acknowledges a message through ``tuple_in`` and ``tuple_ack``; reading it there is what takes it off the list.

* **Whose mail.** The engine reads the mailbox of the identity the request's token names
  (``POST /v1/tuples/mailbox_peek``, owner-only); nothing here names a mailbox. Under Codex the token is the calling
  thread's (``thread_identity``), under Claude the session's.
* **No identity.** A Codex thread has none until its first nexus tool call, and this look never makes one
  (nexus-fban1). Such a thread has no mailbox, so the answer is empty, with no engine read. An engine that could not be
  asked whether the thread has one is a failure, not this.
* **What moves.** The cursor is per thread (Codex) or per session (Claude), in memory: a reference is shown once, a
  restart shows pending mail again once (Sam, OQ4 / nexus-c6t9v.1.1). A prompt cancelled while reading or resolving
  senders leaves the last shown cursor in place (Step 16).
* **Sender labels.** Each line says who the message claims to be from and whether the engine backs it: confirmed,
  mismatch (the engine resolves the sender's session to another identity) or unresolved (it could not be looked up).
  The three are worded apart; an unresolved sender is never called a mismatch (``tuple_sender``).
* **Failure.** No usable token on a thread that may have mail (no network call), a refused or failed read, a read past
  the deadline and an open breaker all return the one fixed notice :data:`NOTICE_UNCHECKED`; the message stays where it is. One variant: a thread whose
  identity a running process holds has no token and says so, :data:`NOTICE_HELD` (the same sentence, then the holder's pid
  in a fixed shape; a deliberate extension of OQ9, nexus-c6t9v.2.16). An engine without
  ``mailbox_peek_supported`` in ``GET /version`` is "too old", said once per process, and the route is never called
  (OQ9, nexus-c6t9v.1.3; a 404 is not read as "too old").
* **Time.** In Codex the identity bind, capability probe, and engine read share :data:`READ_DEADLINE_S` (OQ5/8,
  nexus-c6t9v.1.2). Sender lookups get at most another :data:`nexus.tuple_sender.SENDER_LOOKUP_S` (half a second), under the hook's 3 s timeout. Codex declares
  timeouts in whole seconds. After :data:`BREAKER_FAILURES` consecutive failures the engine is not asked for
  :data:`BREAKER_SKIP_S`. One success resets the count.
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

HOOK_EVENT = "UserPromptSubmit"
#: The engine read, capability probe included (OQ5/8). The hook's declared timeout is 3 s (whole seconds only; the design budget was 2.5 s).
READ_DEADLINE_S: float = 1.5
BREAKER_FAILURES: int = 3
BREAKER_SKIP_S: float = 60.0
#: One read window, as the engine returns it.
MAX_REFERENCES: int = 8
#: The most characters ``additionalContext`` carries: a header and eight lines are well under it.
MAX_CONTEXT_CHARS: int = 2000
#: Scopes whose cursor is kept; the least recently used is let go (its mail is shown again once).
MAX_SCOPES: int = 64

REFERENCE_PREFIX = "Nexus mailbox reference "
NOTICE_UNCHECKED = "Nexus: mail could not be checked."
NOTICE_HELD = ("Nexus: mail could not be checked: this thread's identity is held by {who}. It is taken up here when that "
               "process ends.")
NOTICE_ENGINE_OLD = "Nexus: this engine cannot list mailbox references, so mail could not be checked."
HEADER = ("Nexus mailbox: {n} message reference{s} pending. Message bodies are not shown here: read and acknowledge "
          "them with tuple_in and tuple_ack.")

_ID = re.compile(r"[a-f0-9]{64}")
_IDENTITY = re.compile(r"i[0-9]{1,18}")
_AGENT = re.compile(r"a[0-9a-f]{16}")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_REF_KEYS = frozenset({"id", "created_at", "from", "sender_session"})
_CREATED_AT = re.compile(r"[0-9T:.+\-Z]{10,40}")


@dataclass
class Deps:
    """What the tool reads from the world, so a test can stand in for each part."""

    scope: Callable[[], str]
    #: The usable identity token record of the call, or None.
    token: Callable[[], Any]
    #: ``GET /version``'s ``mailbox_peek_supported`` is true; raises when the question cannot be asked.
    capability: Callable[[float], bool]
    #: ``POST /v1/tuples/mailbox_peek`` with this body; raises on any failure.
    read: Callable[[dict[str, Any], float], Any]
    #: ``session id -> identity id or ""``, as :func:`nexus.tuple_sender.sender_resolver` builds it.
    identity_of: Callable[[], Callable[[str], str]]
    clock: Callable[[], float] = time.monotonic
    #: Who holds the identity this thread is waiting for (``pid 4101``), or ``""``: said in place of the fixed notice when
    #: there is no token because a running process holds the thread's identity (RDR-268 Open Question 3).
    held_by: Callable[[], str] = lambda: ""
    #: Whether the thread of the call has no identity at all, so no mailbox: there is no token and nothing went wrong.
    no_identity: Callable[[], bool] = lambda: False


@dataclass
class _State:
    lock: threading.Lock = field(default_factory=threading.Lock)
    cursors: OrderedDict[str, tuple[str, str]] = field(default_factory=OrderedDict)
    failures: int = 0
    open_until: float = 0.0
    capability: bool | None = None
    old_said: bool = False


_STATE = _State()
_READ_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar("mailbox_peek_read_deadline", default=None)


@contextmanager
def read_budget() -> Iterator[float]:
    """Share the prompt's read deadline with the Codex identity bind that runs before the tool."""
    deadline = time.monotonic() + READ_DEADLINE_S
    token = _READ_DEADLINE.set(deadline)
    try:
        yield deadline
    finally:
        _READ_DEADLINE.reset(token)


def refuse_arguments(server: Any) -> None:
    """Make *server*'s ``mailbox_peek`` refuse any argument (nexus-c6t9v.1.19). FastMCP drops an argument a tool does not
    declare, so a call naming another mailbox would otherwise do one read of the caller's own and move its cursor. Setting
    ``extra="forbid"`` on this one tool's argument model makes validation fail first, before the body runs: no token
    lookup, no engine request, cursor untouched. Other tools keep FastMCP's default. Raises when the tool is absent, so a
    rename fails at import."""
    model = server._tool_manager.get_tool("mailbox_peek").fn_metadata.arg_model
    model.model_config["extra"] = "forbid"
    model.model_rebuild(force=True)


def reset_for_tests() -> None:
    global _STATE
    _STATE = _State()


def response(text: str) -> str:
    """The hook response carrying *text*; "" for nothing to say. Codex's ``UserPromptSubmit`` parser appends whatever
    ``additionalContext`` holds, an empty string included, so an empty answer is empty tool text, which Codex takes as a
    no-op (hooks/src/events/user_prompt_submit.rs, rust-v0.177.4)."""
    if not text:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": HOOK_EVENT, "additionalContext": text}})


def _bounded(fn: Callable[[float], Any], deadline: float, clock: Callable[[], float]) -> Any:
    """Charge worker startup to the shared budget. The caller checks the deadline again before committing a result:
    a worker can finish after the deadline and still be gone by the time the caller wakes up."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError("mailbox deadline expired before the request")
            box["value"] = fn(remaining)
        except BaseException as exc:  # noqa: BLE001 -- carried to the caller
            box["error"] = exc

    worker = threading.Thread(target=contextvars.copy_context().run, args=(run,), daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - clock()))
    if worker.is_alive():
        raise TimeoutError("mailbox deadline expired while waiting for the engine")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _failed(deps: Deps, why: str) -> str:
    _count_failure(deps.clock(), why)
    return response(NOTICE_UNCHECKED)


def _count_failure(now: float, why: str) -> None:
    with _STATE.lock:
        _STATE.failures += 1
        if _STATE.failures >= BREAKER_FAILURES:
            _STATE.open_until = now + BREAKER_SKIP_S
    _log.warning("mailbox_peek_unchecked", why=why, failures=_STATE.failures)


def _count_success() -> None:
    """The engine answered: the breaker counts consecutive failures, so the run starts again."""
    with _STATE.lock:
        _STATE.failures = 0
        _STATE.open_until = 0.0


def breaker_open() -> bool:
    """Whether the breaker skips the engine now. The Codex identity bind reads it so an open breaker costs no bind wait."""
    return _STATE.open_until > time.monotonic()


def bind_timed_out() -> None:
    """Count a Codex identity bind still running at the read deadline as one failure: a silent engine on a thread that
    never bound reaches the breaker like any other (GH-1711)."""
    _count_failure(time.monotonic(), "bind:timeout")


def _note_refusal(exc: Exception, held: str | None) -> bool:
    """A refusal of the token on the engine read: tell the call's own lease, so its next call starts the identity again
    (Open Question 1). That is a 401, whose body is a bare ``unauthorized`` and cannot be told from any other (so any 401
    counts), or a 403 whose error is ``identity_token_required``; a scope refusal, an edge 403, a server error or a timeout
    are not. *held* is the token the read carried: the lease ignores a refusal of one it no longer holds. True when *exc* is
    such a refusal. Never raises."""
    try:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if status == 403:
            from nexus.identity import token_contract  # noqa: PLC0415 — deferred, as in :func:`_scope`

            body = response.json()
            if not isinstance(body, dict) or body.get("error") != token_contract.TOKEN_REQUIRED_CODE:
                return False
        elif status != 401:
            return False
        from nexus.mcp import thread_identity  # noqa: PLC0415

        thread_identity.suspect_current(held)
        return True
    except Exception as noted:  # noqa: BLE001 -- the prompt's answer never depends on the lease being told
        _log.debug("mailbox_peek_refusal_not_noted", error=type(noted).__name__)
        return False


def _rebound_token(held: str | None) -> str | None:
    """The token the call's own lease holds after starting the identity again, when it differs from *held*; else None.
    Never raises: a start that fails leaves today's notice."""
    try:
        from nexus.mcp import thread_identity  # noqa: PLC0415

        return thread_identity.rebind_current(held)
    except Exception as failed:  # noqa: BLE001 -- the notice stands
        _log.debug("mailbox_peek_rebind_failed", error=type(failed).__name__)
        return None


def _read_noting_refusal(read: Callable[[dict[str, Any], float], Any], payload: dict[str, Any], timeout: float,
                         held: str | None, clock: Callable[[], float] = time.monotonic) -> Any:
    """*read*, with a refusal noted on the thread that raised it: a store that re-mints and retries a 401 can outlive the
    caller's deadline, and the refusal must not be lost with it. A noted refusal also starts the call's own process-owned lease
    again (:func:`_rebound_token`) and, when that gave a new token, reads once more with it inside what is left of *timeout*,
    so the prompt that met the refusal is answered. There is no second retry, and none when the token did not change. This
    runs in the worker the read deadline bounds: a rebind that does not fit leaves the caller its notice, completes here, and
    its answer is dropped with the cursor unmoved, so no mail is lost."""
    started = clock()
    try:
        return read(payload, timeout)
    except Exception as exc:  # noqa: BLE001 -- re-raised unless the rebind below gives another try
        if not _note_refusal(exc, held):
            raise
        fresh = _rebound_token(held)
        left = timeout - (clock() - started)
        if fresh is None or left <= 0:
            raise
    try:
        return read(payload, left)
    except Exception as exc:  # noqa: BLE001 -- re-raised
        _note_refusal(exc, fresh)
        raise


def _valid(raw: Any) -> list[dict[str, Any]]:
    """The references of an engine answer, or ValueError. Only ``messages``, at most eight, each with exactly the four
    fields, a 64-hex id and a plain timestamp: nothing else, so nothing a sender wrote besides ``from`` can pass."""
    if not isinstance(raw, dict) or set(raw) != {"messages"} or not isinstance(raw["messages"], list):
        raise ValueError("unexpected answer shape")
    refs = raw["messages"]
    if len(refs) > MAX_REFERENCES:
        raise ValueError("more references than a window")
    for ref in refs:
        if (not isinstance(ref, dict) or set(ref) != _REF_KEYS or not isinstance(ref["id"], str)
                or not _ID.fullmatch(ref["id"]) or not isinstance(ref["created_at"], str)
                or not _CREATED_AT.fullmatch(ref["created_at"])):
            raise ValueError("unexpected reference shape")
    return refs


def _sender(ref: dict[str, Any], identity_of: Callable[[str], str]) -> str:
    """The sender part of one line. ``from`` is a claim the writer typed: it is printed only in a known shape."""
    from nexus import tuple_sender as ts  # noqa: PLC0415 -- stdlib-only leaf, loaded on use

    claim = ref["from"] if isinstance(ref["from"], str) else None
    shown = claim if claim and (_IDENTITY.fullmatch(claim) or _AGENT.fullmatch(claim) or _UUID.fullmatch(claim)) else None
    stamp = ref["sender_session"]
    case = ts.sender_case(claim, stamp, identity_of=identity_of)
    who = f"from {shown}" if shown else "from a sender whose name is not shown"
    if case is None:
        return who if claim else "with no sender named"
    if case == ts.CASE_UNRESOLVED:
        return f"{who}, unverified: the engine could not be asked about the sender's binding"
    if case == ts.CASE_NULL:
        return f"{who}, unattested: the engine has no session on record for the writer"
    if case == ts.CASE_AGENT:
        session = ts.canonical_session(stamp)
        return f"{who}, agent mail" + (f" sent under session {session}" if session else "")
    return f"{who}, unverified: the claimed name does not match the session the engine recorded"


def _labelled(refs: list[dict[str, Any]], identity_of: Callable[[str], str]) -> list[tuple[tuple[str, str], str]]:
    """Pair each engine cursor with its line. Resolve senders once and outside the cursor lock."""
    return [((r["created_at"], r["id"]), f"{REFERENCE_PREFIX}{r['id']} {_sender(r, identity_of)}") for r in refs]


def _notice(rows: list[tuple[tuple[str, str], str]]) -> tuple[str, tuple[str, str] | None]:
    """Return the bounded text and the last reference actually included in it."""
    lines: list[str] = []
    last = None
    header = ""
    for position, line in rows:
        candidate = HEADER.format(n=len(lines) + 1, s="s" if lines else "")
        if len(candidate) + sum(len(x) + 1 for x in lines) + len(line) + 1 > MAX_CONTEXT_CHARS:
            break
        lines.append(line)
        last, header = position, candidate
    return "\n".join([header, *lines]), last


def render(refs: list[dict[str, Any]], identity_of: Callable[[str], str]) -> str:
    """The bounded notice text for *refs*, with a sender label on each line."""
    return _notice(_labelled(refs, identity_of))[0]


def _order(cursor: tuple[str, str]) -> tuple[datetime, str]:
    """The engine orders by instant then byte id. Fractional seconds and offsets can vary on the wire."""
    return datetime.fromisoformat(cursor[0]), cursor[1]


def peek(deps: Deps | None = None) -> str:
    """The tool body: a hook response, never an exception, never a message body."""
    deps = deps or default_deps()
    try:
        return _peek(deps)
    except Exception as exc:  # noqa: BLE001 -- the prompt stays usable, whatever went wrong here
        return _failed(deps, type(exc).__name__)


def _held_by(deps: Deps) -> str:
    try:
        who = deps.held_by()
    except Exception:  # noqa: BLE001 -- the fixed notice stands when the holder cannot be named
        return ""
    return who if re.fullmatch(r"pid [0-9]{1,10}( on [A-Za-z0-9._-]{1,64})?", who or "") else ""


def _no_identity(deps: Deps) -> bool:
    try:
        return bool(deps.no_identity())
    except Exception:  # noqa: BLE001 -- not known to have none: the fixed notice stands
        return False


def _check_cancelled() -> None:
    """The MCP SDK runs sync tools in an AnyIO worker. Check the request scope there, not in the engine thread."""
    from anyio import from_thread  # noqa: PLC0415

    try:
        from_thread.check_cancelled()
    except RuntimeError:
        # Direct, in-process callers have no AnyIO worker scope. Cancellation itself is a BaseException.
        pass


def _peek(deps: Deps) -> str:
    started = deps.clock()
    deadline = _READ_DEADLINE.get()
    if deadline is None:
        deadline = started + READ_DEADLINE_S
    if _STATE.open_until > started or started >= deadline:
        return response(NOTICE_UNCHECKED)
    try:
        record = deps.token()
    except Exception:  # noqa: BLE001 -- a session conflict is "no token" here
        record = None
    if record is None:  # no token: no network call, nothing for the breaker
        who = _held_by(deps)
        if who:
            return response(NOTICE_HELD.format(who=who))
        if not _no_identity(deps):
            return response(NOTICE_UNCHECKED)
        _count_success()  # the engine answered that this thread has none: a run of failures ends here
        return response("")
    held = getattr(record, "token", None)
    scope = deps.scope()
    supported = _STATE.capability
    if supported is None:
        try:
            if deps.clock() >= deadline:
                return response(NOTICE_UNCHECKED)
            supported = bool(_bounded(deps.capability, deadline, deps.clock))
        except Exception as exc:  # noqa: BLE001 -- not asked, not cached: the next prompt asks again
            return _failed(deps, f"capability:{type(exc).__name__}")
        if deps.clock() >= deadline:
            return response(NOTICE_UNCHECKED)  # no read budget left, no cached verdict
        _STATE.capability = supported
    if not supported:
        with _STATE.lock:
            first = not _STATE.old_said
            _STATE.old_said = True
        return response(NOTICE_ENGINE_OLD if first else "")
    payload: dict[str, Any] = {}
    with _STATE.lock:
        cursor = _STATE.cursors.get(scope)
    if cursor is not None:
        payload["since"] = {"created_at": cursor[0], "id": cursor[1]}
    if deps.clock() >= deadline:
        return response(NOTICE_UNCHECKED)

    def read(remaining: float) -> Any:
        return _read_noting_refusal(deps.read, payload, remaining, held, deps.clock)

    try:
        refs = _valid(_bounded(read, deadline, deps.clock))
        if deps.clock() >= deadline:
            raise TimeoutError("mailbox read finished after the deadline")
    except Exception as exc:  # noqa: BLE001
        return _failed(deps, f"read:{type(exc).__name__}")
    # The breaker measures engine reads. Sender lookups can outlast failures on other threads.
    _count_success()
    _check_cancelled()  # includes the re-read after a refused token
    rows = _labelled(refs, deps.identity_of())
    with _STATE.lock:
        # Another call for this thread may have shown some or all of this window during the lookup.
        current = _STATE.cursors.get(scope)
        if current is not None and current != cursor:
            floor = _order(current)
            rows = [row for row in rows if _order(row[0]) > floor]
        text, last = _notice(rows)
        result = response(text)
        _check_cancelled()
        if last is not None:
            _STATE.cursors[scope] = last
            _STATE.cursors.move_to_end(scope)
            while len(_STATE.cursors) > MAX_SCOPES:
                _STATE.cursors.popitem(last=False)
    return result


# ── the production wiring ────────────────────────────────────────────────────


def _scope() -> str:
    from nexus.mcp import thread_identity  # noqa: PLC0415

    thread = thread_identity.current_thread()
    if thread:
        return f"thread:{thread}"
    return "session:" + (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("NX_SESSION_ID") or "process")


def _token() -> Any:
    from nexus.identity import token_header  # noqa: PLC0415

    return token_header.verified_current()


def _capability(timeout: float) -> bool:
    from nexus.db.http_vector_client import _get  # noqa: PLC0415 -- the one /version reader the capability flags use

    info = _get("/version", timeout=timeout)
    if not isinstance(info, dict):
        raise ValueError("/version did not answer an object")
    return info.get("mailbox_peek_supported") is True


def _read(payload: dict[str, Any], timeout: float) -> Any:
    from nexus.db.data_token import mint_deadline  # noqa: PLC0415
    from nexus.mcp_infra import t2_ctx  # noqa: PLC0415

    with mint_deadline(timeout), t2_ctx() as db:
        return db.tuples._post("/mailbox_peek", payload, mutates=False, timeout=timeout)


def _identity_of() -> Callable[[str], str]:
    from nexus.mcp.push_notices import _sender_lookup  # noqa: PLC0415 -- the receiver lookup nexus-didxm added

    return _sender_lookup()


def _held_by_thread() -> str:
    from nexus.mcp import thread_identity  # noqa: PLC0415

    return thread_identity.held_by()


def _no_identity_thread() -> bool:
    from nexus.mcp import thread_identity  # noqa: PLC0415

    return thread_identity.no_identity()


def default_deps() -> Deps:
    return Deps(scope=_scope, token=_token, capability=_capability, read=_read, identity_of=_identity_of, held_by=_held_by_thread,
                no_identity=_no_identity_thread)
