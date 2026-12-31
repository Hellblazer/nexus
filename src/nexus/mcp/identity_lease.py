# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The MCP server's half of session identity (RDR-253 Step 3): handover, renewal, refresh, fork row, pending bind, end.

Standalone MCP hosts opt into a fresh, process-owned identity. Its lease lives in memory and ends on disconnect.
For Claude Code, the SessionStart hook binds and writes the process's token file; this module keeps the binding alive from the
server, which is the one process that outlives every ``/clear``:

* **token read.** A new server reads the token file of its own Claude process (its pid and the registry's
  ``startedAt``), polling once a second for up to 30 seconds, since the hook and the server start together; if the
  file has not appeared it runs unbound and keeps looking on every heartbeat.
* **heartbeat re-read.** Every heartbeat it re-reads the file and adopts the identity and generation it finds, so a
  cross-seat ``/resume`` or a take-over reaches it within a minute even if the T1 handoff marker was lost.
* **renewal** every 60 seconds; **refresh** once the token has under 50 minutes of life left (so a sleep under about
  50 minutes never lapses it), through ``bind`` with the same generation, which rewrites the process's one token file. A renewal or refresh from a superseded generation is refused: the server
  stops writing identity state and says so.
* **lapse.** A token that ran out (an engine outage or a sleep over its life) cannot be refreshed. The lease binds the
  identity again from the same process with no token, which keeps the generation: a Claude-owned lease through
  :func:`nexus.identity.lapse_rebind.rebind_holder`, which binds nothing for a seat that was released, ended or taken
  over (the next SessionStart decides), a process-owned one through :meth:`IdentityLease._recover_lapse`.
* **fork row.** ``/branch`` runs no hook. When the registry entry of its Claude process names a session id the
  index does not know, the server appends the ``fork`` row at the renewal after the one that first sees it: on
  ``/clear`` Claude writes the new id before the SessionStart hook binds it, and one renewal of grace lets the hook
  bind it first.
* **pending bind.** While unbound it looks for the pending file of its own Claude process (the hook's registry wait
  timed out), binds from it with the data credential and deletes it. That credential may start, resume, fork,
  refresh and end a binding and create an ephemeral identity, and the pending bind needs nothing else.
* **removed.** An identity the engine answers ``404 unknown_identity`` for on a renewal, refresh or release is gone
  for good (retention removes a leased ephemeral 30 days after it lapses, a purge removes an ended one). The lease drops
  it: nothing renews it, its mailbox is no longer delivered, and this process's token files that name it are deleted, so
  nothing offers it as a sender. A new one is bound in its place on the same heartbeat: a process-owned lease as it binds
  its first (a Codex thread only once a call asks, never on a look), a Claude-owned one as its pending bind does, by the
  policy table's row for a resume of a session no index has.
* **end.** On a clean shutdown it appends ``end`` with its expected generation, so a late ``end`` from a superseded
  process is refused, and deletes its token file.
* **release.** A resumable lease whose thread is let go while the process runs (a Codex thread evicted for the cap) is
  closed by :meth:`release_identity`, which the registry (``thread_identity``) drives from a worker of its own: one attempt
  sends ``release`` of the ephemeral identity (a data credential with its own token, the tenant credential with the
  process alone), so another serving the thread takes it up at once, within 30 days (RDR-268 Step 8). The attempt
  says whether it landed, must be tried again (an engine that cannot be reached, a 5xx, 408, 429, a token that a refresh cures) or was
  refused for good (an engine before the route, a promoted seat, another holder), and the registry keeps the lease renewing
  between attempts. A refused release leaves the identity open and held by this process until it exits.

One thread per server (:func:`start`); :meth:`IdentityLease.tick` is one heartbeat and holds the logic, so a test
drives it with a fixed clock and no thread.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import os
import re
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import structlog

from nexus.identity import token_contract
from nexus.identity.bind_client import SCOPE_DATA, IdentityApiError, IdentityClient, IdentityUnavailableError, evidence_body
from nexus.identity.binder import NX_SEAT_ENV, BindOutcome, LaunchFacts, SessionBinder
from nexus.identity.holder import GONE, Processes, check_holder, epoch_seconds, holder_process, normalise_instant, read_registry_entry
from nexus.identity.lapse_rebind import HolderFacts, NotHolder, rebind_holder
from nexus.identity.pending import delete_pending, discard_pending, parse_pending_name, pending_files, pending_path, take_pending
from nexus.identity.token_file import (
    TokenFile, ancestor_token_path, delete_files_naming, delete_token_file, identity_dir, read_token_file, update_token_file,
)

_log = structlog.get_logger(__name__)

HEARTBEAT_S: float = 60.0
STARTUP_POLL_S: float = 1.0
STARTUP_WINDOW_S: float = 30.0
THREAD_POLL_S: float = 1.0
DEFAULT_TOKEN_LIFE_S: float = 3600.0
#: How long a shutdown waits for the Claude process to exit before deciding the shutdown is not a session end.
CLAUDE_EXIT_WAIT_S: float = 1.5
#: After a wake the engine may not be reachable for a few seconds (the network is coming back): a refresh the wake owes is
#: retried at this interval, not left for the next 60-second heartbeat.
WAKE_RETRY_S: float = 5.0
#: The retry doubles on each failed attempt and stops at the heartbeat, so an engine that stays down is asked once a minute.
WAKE_RETRY_MAX_S: float = HEARTBEAT_S
#: A wake is seen as the wall clock running this far ahead of the monotonic clock between two ticks (a sleep moves only the
#: wall clock on macOS and Linux), or as this long without a tick on any platform: where the monotonic clock counts sleep
#: too (Windows) the first signal shows nothing, and a process stalled this long may have slept without it.
WAKE_JUMP_S: float = HEARTBEAT_S
WAKE_GAP_S: float = 3 * HEARTBEAT_S
#: The one log line for a token that cannot be refreshed any more (engine 0.1.198: a refresh or fork needs a live token).
#: Refreshing stops until the identity is bound again (:meth:`IdentityLease._recover_holder_lapse`, :meth:`_recover_lapse`).
#: Seconds a call that finds its lease unready leaves between its own attempts to ready it. A heartbeat keeps its own
#: schedule; this bounds what a run of tool calls costs while the engine is down.
ENSURE_RETRY_S = 5.0
TOKEN_LAPSED_NOTICE = ("identity expired during sleep or while the engine was unreachable. The MCP server takes it up again: "
                       "a session hosted by Claude Code at its next heartbeat (or now, with `nx identity renew`), a standalone "
                       "or Codex server at its next tool call.")


#: What :meth:`IdentityLease.release_identity` answers.
RELEASED = "released"      # the engine freed the identity (or this lease holds none): nothing is left to do
RETRY = "retry"            # not freed, and a later attempt may free it: an outage, a 5xx, 408, 429, a token a refresh cures
REFUSED = "refused"        # not freed, and never will be by asking again: the identity stays open and held
#: The 4xx answers that say "later", not "no": request timeout and too many requests. Any other 4xx is a refusal.
TRANSIENT_STATUSES = frozenset({408, 429})
#: Seconds each phase of the release request (connect, write, read, pool wait) may take, so the send lasts at most four times
#: this (10 s). The registry's wait for a send in flight (``thread_identity.RELEASE_WAIT_S``) outlasts it.
RELEASE_SEND_TIMEOUT_S = 2.5


@dataclass(frozen=True)
class ProcessSession:
    """Evidence for a host that allocates one MCP process per session."""

    session_id: str
    name: str
    host: str
    pid: int
    started_at: int
    proc_start: str
    #: The host session outlives this process (a Codex thread): its identity stays open at exit, and the next process
    #: for the same session id takes it up again (:meth:`IdentityLease._resume_process`). A lease let go while the process
    #: runs releases it first (:meth:`IdentityLease.release_identity`).
    resumable: bool = False


@dataclass(frozen=True)
class Held:
    """What :meth:`IdentityLease._resume_process` answers when a running process holds the identity (the engine's 409
    ``held``): the identity is not taken, and no other is made in its place (RDR-268 Open Question 3, option C)."""

    holder: Mapping[str, Any]


@dataclass
class TickReport:
    """What one lease tick did, for tests and the log."""

    adopted: bool = False
    pending_bound: bool = False
    renewed: bool = False
    refreshed: bool = False
    #: A Claude-owned lease whose token had run out bound its identity again and holds a fresh one.
    recovered: bool = False
    forked: bool = False
    superseded: bool = False
    #: The engine had no record of the identity (the lease dropped it), and whether another was bound in its place.
    removed: bool = False
    rebound: bool = False
    error: str | None = None
    #: :attr:`IdentityLease.nothing_to_take_up` as this tick left it, read under the tick lock that writes it.
    nothing_to_take_up: bool = False


#: RDR-253 Step 5: called with the new identity whenever a lease adopts one (a late token file, a switch, a
#: take-over). The subscription set registers here so ``mailbox/<identity>`` is delivered from the moment the
#: binding exists, not only when the set happened to load after it.
_IDENTITY_LISTENERS: list[Callable[[str | None], None]] = []


#: A listener's scope: the session id of the subscription set that registered it. A lease with a ``notify_scope`` (one per
#: Codex thread) notifies the listeners of that scope and the unscoped ones, never another thread's set; a lease with none
#: (the process's own) notifies everyone.
_LISTENER_SCOPES: dict[Callable[[str | None], None], str] = {}


def add_identity_listener(callback: Callable[[str | None], None], *, scope: str | None = None) -> None:
    """Register *callback*; it is called at once with the current lease's identity when one is bound. With *scope*, only the
    notifications of a lease of that scope (or of none) reach it."""
    _IDENTITY_LISTENERS.append(callback)
    if scope is not None:
        _LISTENER_SCOPES[callback] = scope
    lease = _LEASE
    if lease and lease.bound:
        callback(lease.identity)


def remove_identity_listener(callback: Callable[[str | None], None]) -> None:
    """Drop *callback* (a no-op when it is not registered): a torn-down subscription set stops being told."""
    try:
        _IDENTITY_LISTENERS.remove(callback)
    except ValueError:
        pass
    _LISTENER_SCOPES.pop(callback, None)


def _notify_identity(identity: str | None, scope: str | None = None) -> None:
    for callback in list(_IDENTITY_LISTENERS):
        wanted = _LISTENER_SCOPES.get(callback)
        if scope is not None and wanted is not None and wanted != scope:
            continue  # another thread's set: this lease's identity moving is none of its business
        try:
            callback(identity)
        except Exception as exc:  # noqa: BLE001 -- a listener's failure never stops the lease
            _log.warning("identity_listener_failed", error=str(exc))


#: The current lease of each notify scope (nexus-hxa24). A Codex thread that comes back waits for its evicted lease's
#: release only up to ``thread_identity.RELEASE_WAIT_S``, so the replaced lease can still be shutting down after the new
#: one bound; its late None must not reach the set that now listens for the new lease. A scope is owned by the newest
#: lease (by construction order) that has bound: a lease built earlier than the owner tells nobody. Before the new lease
#: binds the old one is still heard, so a new lease that never binds (engine down, identity held) does not silence it,
#: and the new lease's bind notice corrects a set the old one cleared meanwhile. Weak values: an owner dropped unclosed
#: leaves no entry behind.
_SCOPE_OWNERS: weakref.WeakValueDictionary[str, IdentityLease] = weakref.WeakValueDictionary()
#: Held across the owner check AND the delivery, so a replaced lease cannot pass the check and deliver after the new
#: owner's notice. Re-entrant, for a listener that notifies in turn. The listeners it is held over do not block: the
#: subscription set's ``set_identity`` bumps a version and hands its change to the waiter's own loop.
_SCOPE_LOCK = threading.RLock()
_LEASE_ORDER = itertools.count()

#: True while the work is a look, not a call that asks for an identity (:func:`resume_only`).
_RESUME_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("nx_identity_resume_only", default=False)


@contextlib.contextmanager
def resume_only() -> Iterator[None]:
    """The work inside is a look (a Codex thread's prompt-time ``mailbox_peek``, RDR-268), not a call that asks for an
    identity (nexus-fban1). A resumable lease built or made ready here takes up the identity its session already has, live,
    and creates none: not a first one, and not a replacement for one that ended or was released, whether or not a call has
    asked the lease before. A lease built here, or one a look here found nothing for, stays so, the heartbeat included,
    until :meth:`IdentityLease.ensure_live` runs outside. A lease that is not resumable is unaffected."""
    token = _RESUME_ONLY.set(True)
    try:
        yield
    finally:
        _RESUME_ONLY.reset(token)


def looking() -> bool:
    """Whether the work now is a look (:func:`resume_only`)."""
    return _RESUME_ONLY.get()


class IdentityLease:
    """The owner is a standalone MCP session or the nearest Claude ancestor.

    Two locks. ``_tick_lock`` serialises a heartbeat and a shutdown and is held across the engine calls; ``_lock``
    guards the in-memory state only and is never held across I/O, so a caller on the asyncio loop
    (:meth:`adopt_marker`) is never made to wait on the engine. *close_client* makes the lease close the engine client
    the factory made (production); a test that shares its client leaves it open."""

    def __init__(self, *, client_factory: Callable[[], Any], config_dir: Path, claude_pid: int | None = None,
                 procs: Processes | Any | None = None, clock: Callable[[], float] = time.time,
                 client_version: str | None = None, sleep: Callable[[float], None] = time.sleep,
                 close_client: bool = False, monotonic: Callable[[], float] | None = None,
                 fork_grace: bool = True, process_session: ProcessSession | None = None,
                 notify_scope: str | None = None) -> None:
        self._factory = client_factory
        self._notify_scope = notify_scope
        self._idir = identity_dir(config_dir)
        if (process_session is None) == (claude_pid is None):
            raise ValueError("Expected exactly one session owner")
        self._claude_pid = claude_pid or 0
        self._process_session = process_session
        self._procs = procs if procs is not None else Processes()
        self._clock = clock
        self._sleep = sleep
        self._version = client_version
        self._close_client = close_client
        self._fork_grace = fork_grace             # one renewal of grace before a fork row (False: fork at first sight)
        self._client: Any = None
        self._lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._ensure_lock = threading.Lock()      # calls that find the lease unready queue here, so one of them tries
        self._ensure_retry_at = 0.0               # no attempt again before this (the clock's time)
        self._retry_set_by_look = False           # a look set that back-off: it holds other looks back, never a call
        self.identity: str | None = None
        self.generation: int | None = None
        self.token: str | None = None
        self.token_expires_at: float | None = None
        self.token_life_s: float = DEFAULT_TOKEN_LIFE_S
        self.session_id: str | None = None
        self.superseded: bool = False
        self._known_sessions: set[str] = set()
        # Wake detection needs a wall clock and a monotonic clock that belong together: the real pair, or a pair the test
        # injects. An injected wall clock alone (a test that steps it by minutes) never reads as a wake.
        self._mono: Callable[[], float] | None = monotonic or (time.monotonic if clock is time.time else None)
        self._seen: tuple[float, float] | None = None
        self._wake_pending = False
        self._wake_failures = 0                   # failed attempts at the refresh a wake owes: the retry backs off by them
        self._token_lapsed = False
        self._lapse_refused: tuple[str, int] | None = None   # the lapsed binding whose re-bind refusal has been said
        self._suspect = False                     # the engine refused this token on a read while the lease held it live
        self._closed = False                      # shutdown ran: a process-owned lease neither binds nor recovers again
        self._held_by: Mapping[str, Any] | None = None   # the holder that kept this lease from taking its thread's identity up
        self._last_wall: float | None = None      # the wall clock at the last tick, to see a step backwards
        self._fork_sid: str | None = None         # the session id of the fork row in flight, for a once-per-id warning
        self._unknown_sid: str | None = None      # an unknown registry session id seen once: it gets one renewal of grace
        # The binding the engine said it has no record of, so a token file the delete missed is not taken up again; whether
        # a Claude-owned lease still owes a bind in its place, and whether that bind's failure has been said.
        self._removed: tuple[str, str | None] | None = None
        self._rebind_owed = False
        self._rebind_warned = False
        self._retired = False           # evicted: it never makes an identity again (:meth:`retire`)
        self._not_held = False          # a Claude-owned renewal was answered not_held, and no new binding has come since
        # A thread's lease made by a look may only take an identity up, until a call asks for one (:func:`resume_only`).
        self._may_create = not (process_session is not None and process_session.resumable and _RESUME_ONLY.get())
        # The last bind without that permission found no identity to take up. Written only by _bind_process, under the tick
        # lock; due() and the property read it with no lock. One bool: a stale read costs at most one heartbeat, which
        # creates an identity only if a call has asked for one.
        self._nothing_to_take_up = False
        self._fork_warned: set[str] = set()
        self._started = clock()
        self._next_heartbeat = 0.0
        self._next_renew = 0.0
        self._scope_order = next(_LEASE_ORDER)    # last, so a constructor that raised never took a place in its scope

    # ── what the process is ─────────────────────────────────────────────────

    @property
    def held_by_text(self) -> str:
        """Who holds the identity this lease is waiting for (``pid 4101``, with the host when it is not this one's), else
        ``""``. Built from the engine's answer and shown to the model, so only a pid and a host name in a plain shape pass."""
        holder, facts = self._held_by, self._process_session
        if holder is None:
            return ""
        pid, host = holder.get("pid"), holder.get("host")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return ""
        away = isinstance(host, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", host) and (facts is None or host != facts.host)
        return f"pid {pid} on {host}" if away else f"pid {pid}"

    @property
    def bound(self) -> bool:
        return self.identity is not None and not self.superseded and (
            self._process_session is None or not self._token_lapsed)

    @property
    def nothing_to_take_up(self) -> bool:
        """The last attempt found no identity of this session to take up, and made none because only a look had asked."""
        return self._nothing_to_take_up and not self.bound

    def process_record(self) -> TokenFile | None:
        """Snapshot the current in-memory lease for sends and fenced operations."""
        with self._lock:
            facts = self._process_session
            if facts is None or not self.bound or self.identity is None or self.generation is None:
                return None
            return self._record(facts, self.identity, self.generation, self.token, self.token_expires_at)

    @staticmethod
    def _record(facts: ProcessSession, identity: str, generation: int, token: str | None, expires: float | None) -> TokenFile:
        return TokenFile(identity=identity, generation=generation, token=token, expires_at=expires,
                         pid=facts.pid, started_at=facts.started_at, proc_start=facts.proc_start,
                         session_id=facts.session_id, host=facts.host, session_ids=(facts.session_id,))

    def token_path(self) -> Path | None:
        """This process's token file: its Claude pid and the ``startedAt`` the registry records; None until the
        registry file exists."""
        if self._process_session is not None:
            return None
        return ancestor_token_path(self._idir, self._claude_pid, self._procs.sessions_dir)

    def _engine(self) -> Any:
        """One engine client for the life of the lease, rebuilt after a failure to reach the engine."""
        if self._client is None:
            self._client = self._factory()
        return self._client

    def _drop_engine(self) -> None:
        client, self._client = self._client, None
        if client is not None and self._close_client and hasattr(client, "close"):
            with contextlib.suppress(Exception):
                client.close()

    def _process_evidence(self) -> dict[str, Any]:
        """The process a refresh, fork or end speaks for: host, Claude pid, ``startedAt`` and OS start time."""
        if self._process_session is not None:
            facts = self._process_session
            return {"host": facts.host, "pid": facts.pid, "started_at": facts.started_at,
                    "proc_start": facts.proc_start}
        entry = read_registry_entry(self._claude_pid, self._procs.sessions_dir)
        record = read_token_file(self.token_path()) if self.token_path() is not None else None
        start = (record.proc_start if record else None) or normalise_instant(self._procs.os_start(self._claude_pid))
        started_at = entry.started_at if entry else None
        # The host this process's own binding records speaks for it: its token file is the process's own (its pid and
        # startedAt name it), written by whichever client bound it, and the engine compares the host as a string on refresh
        # and fork. Absent a file, the machine's name as of now (Processes.host reads the key probe per call).
        host = record.host if record is not None and record.host else self._procs.host
        return {"host": host, "pid": self._claude_pid, "started_at": started_at,
                "proc_start": start}

    # ── one heartbeat ───────────────────────────────────────────────────────

    def due(self) -> bool:
        """Whether a heartbeat is due now (every second inside the startup window while unbound, else every 60). One is also
        due at once after the wall clock stepped backwards, which would otherwise stall the schedule by the step. None is due
        after a look (:func:`resume_only`) found nothing to take up: only a call asks again."""
        if self._nothing_to_take_up:
            return False
        now = self._clock()
        return now >= self._next_heartbeat or (self._last_wall is not None and now < self._last_wall)

    def tick(self) -> TickReport:
        """One heartbeat: re-read the token file, bind from a pending file while unbound, then renew, refresh and
        append a fork row as due. Never raises: a failure is logged and the next heartbeat tries again."""
        report = TickReport()
        with self._tick_lock:
            now = self._clock()
            unbound_early = not self.bound and now - self._started < STARTUP_WINDOW_S
            self._next_heartbeat = now + (STARTUP_POLL_S if unbound_early else HEARTBEAT_S)
            self._observe_wake(now)
            try:
                if self._process_session is not None:
                    self._take_suspect()
                    if self._closed:
                        pass
                    elif self.identity is None:
                        report.pending_bound = self._bind_process()
                    elif self._token_lapsed and not self.superseded:
                        report.pending_bound = self._recover_lapse()
                else:
                    report.adopted = self._reread()
                    if self.bound:
                        self._drop_own_pending()   # before anything this heartbeat does can unbind the lease
                    elif self.identity is None:
                        report.pending_bound = self._pending_bind()
                        if self.identity is None and self._rebind_owed:
                            report.rebound = self._rebind_removed()
                if self.bound:
                    self._maintain(now, report)
                    if self._token_lapsed and not self.superseded and not self._closed:
                        if self._process_session is not None:
                            report.pending_bound = self._recover_lapse()
                        else:
                            report.recovered = self._recover_holder_lapse()
                else:
                    self._wake_done()                    # nothing to refresh: a later bind brings its own fresh token
                if report.removed and not self._closed:
                    report.rebound = self._bind_process() if self._process_session is not None else self._rebind_removed()
            except IdentityUnavailableError as exc:
                if self._wake_pending and token_contract.usable(self.token, self.token_expires_at, now=now):
                    # the network may be a few seconds behind the wake: try again soon, then less and less often
                    self._next_heartbeat = now + min(WAKE_RETRY_S * 2 ** self._wake_failures, WAKE_RETRY_MAX_S)
                    self._wake_failures += 1
                self._drop_engine()                      # the endpoint may have moved: resolve it again next time
                report.error = f"engine unavailable: {exc}"
                _log.debug("identity_lease_engine_unavailable", error=str(exc))
            except IdentityApiError as exc:
                report.error = f"{exc}"
                _log.warning("identity_lease_refused", error=str(exc), identity=self.identity)
            except Exception as exc:  # noqa: BLE001 — a heartbeat must never kill the server's thread
                report.error = f"{type(exc).__name__}: {exc}"
                _log.warning("identity_lease_tick_failed", error=report.error)
            report.superseded = self.superseded
            report.nothing_to_take_up = self.nothing_to_take_up
        return report

    def _observe_wake(self, now: float) -> None:
        """Note a wake between the last tick and this one: the laptop slept, so the token's life ran on while no tick did.
        The refresh it owes (:meth:`_maintain`) is then made on this tick, whatever the token's age, so the next sleep
        starts from a full life. A wall clock that stepped backwards makes the renewal due on this tick: the schedule is set
        from the wall clock, and would otherwise stall by the size of the step (a renewal gap over 300 seconds lapses the seat).
        A process-owned lease owes the refresh too: a lease whose clock went back believes its token has longer to live than the engine's clock does."""
        previous, self._last_wall = self._last_wall, now
        if previous is not None and now < previous:
            self._next_renew = 0.0
            if self._process_session is not None:   # a Claude-owned lease keeps its own schedule
                self._wake_pending, self._wake_failures = True, 0   # the token's life ran on by the step: refresh on this tick
            _log.info("identity_lease_clock_stepped_back", step_s=round(previous - now))
        if self._mono is None:
            return
        mono = self._mono()
        last, self._seen = self._seen, (now, mono)
        if last is None:
            return
        wall_gap, mono_gap = now - last[0], mono - last[1]
        if wall_gap - mono_gap > WAKE_JUMP_S or wall_gap > WAKE_GAP_S:
            self._wake_pending, self._wake_failures = True, 0
            _log.info("identity_lease_wake", wall_gap_s=round(wall_gap), monotonic_gap_s=round(mono_gap))

    def _reread(self) -> bool:
        """Adopt what the token file says: a new identity or generation (an identity switch, a take-over, a
        refresh by a sibling) or a new token. True when anything changed."""
        path = self.token_path()
        record = read_token_file(path) if path is not None else None
        if record is None:
            return False
        return self._adopt(record)

    def _adopt(self, record: TokenFile) -> bool:
        with self._lock:
            if (record.identity, record.token) == self._removed:
                return False       # a token file the delete missed: the engine has no record of this identity
            self._rebind_owed = False
            changed = (record.identity, record.generation) != (self.identity, self.generation)
            newer_token = record.token != self.token
            if not changed and not newer_token and record.session_id == self.session_id:
                return False
            if changed and self.superseded and self.identity is not None:
                _log.info("identity_lease_readopted", old=self.identity, new=record.identity, generation=record.generation)
            if changed:
                self.superseded = False
                self._next_renew = 0.0
            self._not_held = False
            if newer_token and token_contract.usable(record.token, record.expires_at, now=self._clock()):
                # a live token a hook or `nx identity renew` wrote meanwhile: refreshing works again
                self._token_lapsed, self._lapse_refused = False, None
            self.identity, self.generation = record.identity, record.generation
            self.token, self.token_expires_at = record.token, record.expires_at
            if record.session_id:
                self.session_id = record.session_id
            self._known_sessions.update(record.session_ids)
            if record.session_id:
                self._known_sessions.add(record.session_id)
        if changed:
            self._notify(record.identity if self.bound else None)  # outside the lock: a listener may take its own
        return True

    def adopt_marker(self, *, identity: str | None, generation: int | None, token_file: str | None) -> bool:
        """Adopt the identity a T1 handoff marker names, reading the token file it points at. The path must be this
        process's own token file: a marker naming another path is ignored, never followed. The file is read before
        the state lock is taken, so this never waits on an engine call a heartbeat has in flight."""
        if self._process_session is not None or not identity or token_file is None:
            return False
        own = self.token_path()
        if own is None or Path(token_file) != own:
            _log.warning("identity_marker_path_rejected", marker_path=token_file, own=str(own) if own else None)
            return False
        record = read_token_file(own)
        if record is None or record.identity != identity or (generation is not None and record.generation != generation):
            return False
        return self._adopt(record)

    # ── bound: renew, refresh, fork ─────────────────────────────────────────

    def _maintain(self, now: float, report: TickReport) -> None:
        with self._lock:
            identity, generation = self.identity, self.generation
        if self._process_session is not None and not self._live_token():
            self._token_lapsed = True
            self._notify(None)
            _log.warning("identity_token_lapsed", identity=identity, consequence=TOKEN_LAPSED_NOTICE)
            return
        client = self._engine()
        if now >= self._next_renew:
            try:
                try:
                    if self._process_session is None:
                        self._fork_if_unknown(client, report)
                except IdentityApiError as exc:
                    if (token_contract.is_stale_generation(exc.status, exc.code)
                            or (exc.status == 404 and exc.code == "unknown_identity")
                            or (exc.status == 409 and exc.code in ("not_held", "identity_not_held"))):
                        raise   # the renewal's own handling below: superseded, removed, or the seat is gone
                    # any other refusal of the fork row (a lapsed token is handled inside it) never costs the seat its lease;
                    # a row that stays refused warns once per session id, not once a minute
                    sid, self._fork_sid = self._fork_sid, None
                    if sid not in self._fork_warned:
                        self._fork_warned.add(sid or "")
                        _log.warning("identity_lease_fork_failed", identity=identity, session_id=sid, error=str(exc))
                client.renew(identity, generation, self._version)
                report.renewed = True
                self._not_held = False
            except IdentityApiError as exc:
                if token_contract.is_stale_generation(exc.status, exc.code):
                    self._superseded(exc, identity, generation)
                    return
                if self._drop_removed(exc, identity, generation, report):
                    return
                if exc.status == 409 and exc.code in ("not_held", "identity_not_held"):  # Step 1 / Step 2 spellings
                    if self._process_session is not None:
                        self._superseded(exc, identity, generation)
                        return
                    _log.info("identity_lease_not_held", identity=identity, state=exc.body.get("state"))
                    self._not_held = True
                    self._wake_done()   # nothing to refresh for a seat nobody holds: the next bind brings its own token
                    return  # the seat was released or ended under this process: the token file will say what is next
                raise
            self._next_renew = now + HEARTBEAT_S
        due = (self.token_expires_at is not None
               and self.token_expires_at - now < token_contract.refresh_below(self.token_life_s))
        if self.token and not self._token_lapsed and (due or self._wake_pending):
            self._refresh(client, now, report)   # an unreachable engine raises past this: the wake's refresh is still owed
        self._wake_done()

    def _wake_done(self) -> None:
        """Nothing is owed for a wake any more: it was refreshed, or there is nothing to refresh (a lapsed token, a seat
        nobody holds, an unbound lease). A stale one would make a later rebind's fresh token refresh for no reason."""
        with self._lock:
            self._wake_pending, self._wake_failures = False, 0

    def _live_token(self) -> str | None:
        """The lease's token when it may be sent now; an expired one is not (the engine would read it as none)."""
        with self._lock:
            token, expires = self.token, self.token_expires_at
        return token if token_contract.usable(token, expires, now=self._clock()) else None

    def _lapse(self, exc: IdentityApiError, identity: str | None, held: str | None) -> bool:
        """Whether *exc* is the engine's 403 ``identity_token_required`` for a refresh or fork: the token is gone (engine
        0.1.198 gives an expired token no grace). Refreshing stops and :meth:`tick` binds the identity again right after
        this, and on each later heartbeat until it succeeds: a Claude-owned lease through :meth:`_recover_holder_lapse`, a
        process-owned one through :meth:`_recover_lapse`. A token another writer put in the file meanwhile (a SessionStart
        bind, ``nx identity renew``) is picked up by :meth:`_adopt`. Logged once.

        *held* is the token the lease held when the call went out (the one sent, or the expired one that was not). The
        flag is set only if the lease still holds it: a marker may have adopted a live token while the call was in flight,
        and the refusal is about the old one."""
        if not token_contract.is_token_required(exc.status, exc.code):
            return False
        with self._lock:
            if self.token != held:
                return True            # refused, but the token is not the one refused: leave the new one refreshing
            first, self._token_lapsed = not self._token_lapsed, True
            self._wake_pending, self._wake_failures = False, 0
        if first:
            if self._process_session is not None:
                self._notify(None)
            _log.warning("identity_token_lapsed", identity=identity, consequence=TOKEN_LAPSED_NOTICE)
        return True

    def _refresh(self, client: Any, now: float, report: TickReport) -> None:
        with self._lock:
            identity, generation, held = self.identity, self.generation, self.token
        try:
            view = client.bind(identity, "refresh", generation,
                               evidence_body(client_version=self._version, **self._process_evidence()),
                               token=self._live_token())
        except IdentityApiError as exc:
            if token_contract.is_stale_generation(exc.status, exc.code):
                self._superseded(exc, identity, generation)
                return
            if self._lapse(exc, identity, held) or self._drop_removed(exc, identity, generation, report):
                return
            raise
        report.refreshed = self._take_token(identity, generation, view, now)

    def _take_token(self, identity: str | None, generation: int | None, view: Mapping[str, Any], now: float) -> bool:
        """Hold the token a bind of (*identity*, *generation*) answered and write it to the token file. False for an
        engine that issues none, and when a marker moved the lease to another identity while the call was out."""
        token, life = token_contract.token_from_response(view)
        if token is None:
            return False
        with self._lock:
            if (self.identity, self.generation) != (identity, generation):
                return False
            self.token, self.token_expires_at = token, token_contract.expires_at(life, now=now)
            if life:
                self.token_life_s = life
            self._token_lapsed = False
        self._rewrite_file()
        return True

    def _recover_holder_lapse(self) -> bool:
        """A Claude-owned token ran out (the engine was unreachable past its life, or the machine slept). Bind the
        identity again from the same Claude process with no token and write the fresh one into the token file. A seat
        released, ended or taken over meanwhile stays lapsed, with no bind in its place: the next SessionStart decides.
        An engine that cannot be reached raises, and the next heartbeat tries again. True when a fresh token is held."""
        with self._lock:
            identity, generation = self.identity, self.generation
        if identity is None or generation is None:
            return False
        process = self._process_evidence()
        try:
            view = rebind_holder(self._engine(), identity, generation, HolderFacts(
                host=process["host"], pid=process["pid"], started_at=process["started_at"],
                proc_start=process["proc_start"]), client_version=self._version)
        except NotHolder as exc:
            if self._lapse_refused != (identity, generation):
                self._lapse_refused = (identity, generation)
                _log.warning("identity_lapse_not_recovered", identity=identity, error=str(exc))
            return False
        if int(view["generation"]) != generation or not self._take_token(identity, generation, view, self._clock()):
            return False
        self._lapse_refused = None
        self._wake_done()
        _log.info("identity_lapse_recovered", identity=identity)
        return True

    def _rewrite_file(self) -> None:
        """Write the lease's token (and session id) into the process's token file, as one compare-and-swap under the
        file lock: the hook may have rewritten the file meanwhile (a ``/clear``, a cross-seat ``/resume``), and a
        lease that still holds the old identity must not put it back. A file that names another identity or
        generation than this lease's, or that is gone, is left as it is: the next heartbeat adopts it."""
        path = self.token_path()
        with self._lock:
            identity, generation, token, expires, sid = (self.identity, self.generation, self.token,
                                                         self.token_expires_at, self.session_id)
        if path is None or identity is None or generation is None:
            return

        def swap(current: TokenFile | None) -> TokenFile | None:
            if current is None or (current.identity, current.generation) != (identity, generation):
                return None
            ids = current.session_ids + ((sid,) if sid and sid not in current.session_ids else ())
            # never regress the session id: a hook that wrote a newer one (a /clear) after this lease last read the
            # file is later in the file's own list than the lease's
            newer = current.session_id if (current.session_id and sid in current.session_ids and current.session_id in ids
                                           and ids.index(current.session_id) > ids.index(sid)) else sid
            return TokenFile(**{**current.__dict__, "token": token, "expires_at": expires,
                                "session_id": newer or current.session_id, "session_ids": ids, "written_at": 0.0,
                                "declined_session_id": None})  # the file is stamped anew: a note kept would look new

        update_token_file(path, swap)

    def _fork_if_unknown(self, client: Any, report: TickReport) -> None:
        """``/branch``: a session id in the registry entry of this process that the index does not know."""
        if self._token_lapsed:
            return   # a fork needs a live token too: nothing to send, and the renewal must not wait on it
        entry = read_registry_entry(self._claude_pid, self._procs.sessions_dir)
        sid = entry.session_id if entry else None
        if not sid or sid in self._known_sessions:
            self._unknown_sid = None
            return
        self._fork_sid = sid
        try:
            client.session(sid)
            self._known_sessions.add(sid)
            self._unknown_sid = None
            return
        except IdentityApiError as exc:
            if exc.status != 404:
                raise
        if self._fork_grace and self._unknown_sid != sid:
            # One renewal of grace (develop run 44659989781): on /clear Claude writes the new id into its registry file
            # before the SessionStart hook binds it, and a fork row sent in that gap doubled the /clear's row. A /branch
            # runs no hook, so its id is still unknown at the next renewal and gets its fork row then.
            self._unknown_sid = sid
            return
        # the grace is spent: a refused bind is retried on the next renewal (the id joins _known_sessions once it binds)
        with self._lock:
            identity, generation, prior, held = self.identity, self.generation, self.session_id, self.token
        try:
            view = client.bind(identity, "fork", generation, evidence_body(
                session_id=sid, prior_session_id=prior, client_version=self._version, **self._process_evidence()),
                token=self._live_token())
        except IdentityApiError as exc:
            if self._lapse(exc, identity, held):
                return
            raise
        token, life = token_contract.token_from_response(view)
        with self._lock:
            self._known_sessions.add(sid)
            if (self.identity, self.generation) != (identity, generation):
                return  # moved to another identity while the call was out: the fork row belongs to the old one
            self.session_id = sid
            if token is not None:
                self.token, self.token_expires_at = token, token_contract.expires_at(life, now=self._clock())
        self._rewrite_file()
        report.forked = True
        _log.info("identity_lease_fork_row", identity=identity, session_id=sid, prior=prior)

    def _superseded(self, exc: IdentityApiError, identity: str | None, generation: int | None) -> None:
        """Flag this lease superseded, but only if it still holds the (identity, generation) the refused call was made for:
        a marker that moved it to another identity meanwhile makes the refusal about the old one, not about this."""
        with self._lock:
            if (self.identity, self.generation) != (identity, generation):
                return
            first = not self.superseded
            self.superseded = True
        if first:
            if self._process_session is not None:
                self._notify(None)
            _log.error("identity_lease_superseded", identity=identity, generation=generation, detail=str(exc),
                       consequence="another process holds this identity now; this server stops writing identity state")

    # ── removed: the engine has no record of the identity ───────────────────

    def _drop_removed(self, exc: IdentityApiError, identity: str | None, generation: int | None,
                      report: TickReport | None = None) -> bool:
        """Whether *exc* is the engine's ``404 unknown_identity`` for a call about the identity this lease holds. It is
        final: the lease drops the identity, and *report* says so, for the tick to bind another. Only the engine's code
        counts: a bare 404 is a route that is not there."""
        if exc.status != 404 or exc.code != "unknown_identity" or identity is None:
            return False
        with self._lock:
            if (self.identity, self.generation) != (identity, generation):
                return True        # the lease moved meanwhile: the answer is about the old one
            self._removed = (identity, self.token)
            self.identity = self.generation = self.token = self.token_expires_at = self.session_id = None
            self.superseded = self._token_lapsed = self._suspect = False
            self._wake_pending, self._wake_failures = False, 0
            self._known_sessions = set()
            self._unknown_sid = None
            self._rebind_owed, self._rebind_warned = self._process_session is None, False
        if self._process_session is None:
            delete_files_naming(self._idir, self._claude_pid, identity)
        self._notify(None)
        _log.warning("identity_removed", identity=identity,
                     consequence="the engine has no record of it: it is renewed and offered no more, and mail to it is refused")
        if report is not None:
            report.removed = True
        return True

    def _rebind_removed(self) -> bool:
        """Bind this Claude process again after its identity was removed: the policy table's row for a resume of a
        session no index has, with the data credential, as the pending bind binds. A seat is claimed by ``NX_SEAT`` or
        the launch name only. A hook that binds at the same time is waited for under the creation lock and its identity
        kept. False leaves the bind owed to the next heartbeat."""
        entry = read_registry_entry(self._claude_pid, self._procs.sessions_dir)
        start = normalise_instant(self._procs.os_start(self._claude_pid))
        if entry is None or not entry.session_id or start is None:
            return self._rebind_failed(["identity: not bound, this process has no readable registry file or start time"])
        facts = LaunchFacts(source="resume", session_id=entry.session_id, host=self._procs.host,
                            claude_pid=self._claude_pid, proc_start=start, client_version=self._version,
                            seat=(os.environ.get(NX_SEAT_ENV) or "").strip() or None,
                            pane=(os.environ.get("TMUX_PANE") or "").strip() or None)
        binder = self._binder()
        if not binder.read_registry(facts):
            return self._rebind_failed(["identity: not bound, the registry file is an earlier owner's of this pid"])
        from nexus.hooks.identity_bind import launch_name_of  # noqa: PLC0415 -- only a rebind after a removal needs it

        facts.name, _ = launch_name_of(self._procs, self._claude_pid)   # an unreadable command line is logged there
        outcome = binder.bind(facts)
        if outcome.token_file is None or read_token_file(outcome.token_file) is None:
            if outcome.row == "engine_unavailable":
                self._drop_engine()    # the endpoint may have moved, and no renewal is left to find that out
            return self._rebind_failed(outcome.notices)
        return self._adopt_outcome(outcome, "identity_rebound")

    def _rebind_failed(self, notices: list[str]) -> bool:
        """Say once, per removal, that no identity could be bound in the removed one's place."""
        if not self._rebind_warned:
            self._rebind_warned = True
            _log.warning("identity_rebind_failed", notices=notices,
                         consequence="this session has no mailbox until a later heartbeat binds one")
        return False

    def retire(self) -> None:
        """This lease is on its way out (its thread was evicted): it makes no identity from here on, on a heartbeat that
        already holds it included."""
        self._retired = True

    # ── unbound: the pending bind ───────────────────────────────────────────

    def _creating(self) -> bool:
        """Whether this attempt may make an identity. Not while the work is a look (:func:`resume_only`) at a resumable
        lease, whether or not a call has asked it before. Nor for a lease born of a look, or one a look found nothing for,
        until a call asks (:meth:`ensure_live`)."""
        facts = self._process_session
        looking_at_it = _RESUME_ONLY.get() and facts is not None and facts.resumable
        return self._may_create and not looking_at_it and not self._retired

    def _bind_process(self) -> bool:
        """No SessionStart hook. Bind on the lease thread so engine I/O never blocks initialization."""
        facts = self._process_session
        assert facts is not None
        was_held, self._held_by = self._held_by is not None, None   # only the last answer counts: an outage forgets the holder
        may_create = self._creating()     # read once: a call that asks while this runs makes its own attempt after it
        self._nothing_to_take_up = False
        view = self._resume_process(facts, may_create=may_create) if facts.resumable else None
        if isinstance(view, Held):
            if not was_held:
                _log.info("identity_held_elsewhere", holder=view.holder, consequence="no identity is bound until the holder is gone")
            self._held_by = view.holder
            return False
        if view is None:
            if not may_create or self._retired:     # again: an eviction can fall during the lookup above
                # After a look, no heartbeat may make one either, not even one already past due(): only the next call. Only a
                # look takes the permission back: a heartbeat that did would overwrite what a call asked for while it ran.
                if _RESUME_ONLY.get():
                    self._may_create = False
                self._nothing_to_take_up = True
                return False
            evidence = evidence_body(session_id=facts.session_id, lease="leased", client_version=self._version,
                                     **self._process_evidence())
            client = self._engine()
            if facts.resumable:
                view = client.create_thread(facts.name, evidence)
            else:
                view = client.create_ephemeral(display_name=facts.name, created_by="session", evidence=evidence)
        return self._adopt_process_view(self._process_session, view)

    def _adopt_process_view(self, facts: ProcessSession, view: dict[str, Any]) -> bool:
        token, life = token_contract.token_from_response(view)
        expires = token_contract.expires_at(life, now=self._clock())
        if life:
            self.token_life_s = life
        if not token_contract.usable(token, expires, now=self._clock()):
            self._token_lapsed = True  # retain the identity for shutdown, never mint another on a retry
        else:
            self._token_lapsed = False
        return self._adopt(self._record(facts, view["id"], int(view["generation"]), token, expires))

    def _holder_gone(self, view: dict[str, Any], facts: ProcessSession) -> dict[str, Any] | None:
        """The ``holder_gone`` evidence for *view*'s holder when it is on this host and the check finds it gone."""
        holder = view.get("holder")
        if not isinstance(holder, dict) or view.get("state") not in ("live", "lapsed"):
            return None
        verdict = check_holder(holder, procs=self._procs, host=facts.host, identity_dir=self._idir)
        return holder_process(holder) if verdict.state == GONE else None

    def _resume_process(self, facts: ProcessSession, *, may_create: bool) -> dict[str, Any] | Held | None:
        """Resume the indexed ephemeral identity or the same thread's still-held seat. A session index is historical:
        it can outlive a release, a change of holder or a move to another session. Never follow a seat across those
        changes. Keep a contested seat pending so a fresh bind cannot overwrite its index during a restart. None when
        there is nothing to resume: no indexed session, or (without *may_create*) an indexed one that would take a
        replacement."""
        client = self._engine()
        for attempt in (1, 2):
            try:
                indexed = client.session(facts.session_id)
            except IdentityApiError as exc:
                if exc.status == 404:
                    return None
                raise
            target = indexed["identity"]
            view = client.show(target)
            seat = view.get("kind") == "seat"

            def replace_indexed() -> dict[str, Any] | None:
                if not may_create or self._retired:     # again: an eviction can fall during the lookups above
                    return None
                return client.replace_thread(target, indexed["generation"], facts.name, evidence_body(
                    session_id=facts.session_id, lease="leased", client_version=self._version, **self._process_evidence()))

            if not seat and (view.get("state") == "ended" or view.get("kind") != "ephemeral"):
                return replace_indexed()
            gone = self._holder_gone(view, facts)
            process = facts
            holder = view.get("holder")
            if seat:
                if indexed.get("current_generation") != view["generation"]:
                    if attempt == 1:
                        continue  # a concurrent restart between session and show
                    raise IdentityApiError(409, "binding_changed", "inconsistent thread binding")
                if (view.get("state") not in ("live", "lapsed") or not isinstance(holder, dict)
                        or holder.get("session_id") != facts.session_id):
                    return replace_indexed()
                if indexed.get("generation") != view["generation"]:
                    raise IdentityApiError(409, "binding_changed", "stale session index")
                # The engine alone knows when a lapsed remote holder's reservation has elapsed.
                remote_lapse = view["state"] == "lapsed" and holder.get("host") != facts.host
                if gone is None and not remote_lapse:
                    # LRU eviction drops the lease while this server still runs. Only this exact process and
                    # session may reuse its logical start time. Never borrow another process's evidence.
                    if (holder.get("host") != facts.host or holder.get("pid") != facts.pid
                            or not facts.proc_start or holder.get("proc_start") != facts.proc_start
                            or not isinstance(holder.get("started_at"), int)):
                        return Held(holder)
                    process = replace(facts, started_at=holder["started_at"])
            evidence = evidence_body(session_id=facts.session_id, lease="leased", client_version=self._version,
                                     holder_gone=gone, host=process.host, pid=process.pid,
                                     proc_start=process.proc_start, started_at=process.started_at)
            try:
                if seat:
                    bound = client.resume_thread(target, int(view["generation"]), holder, evidence)
                else:
                    bound = client.bind_ephemeral_thread(target, "resume", int(view["generation"]), evidence)
            except IdentityApiError as exc:
                if exc.status == 409 and exc.code == "generation_conflict" and attempt == 1:
                    continue
                if exc.status == 409 and exc.code in ("held", "holder_mismatch", "generation_conflict"):
                    # a live rival has the identity (``held``), took it between our verdict and our bind
                    # (``holder_mismatch``), or keeps binding it (a second lost compare-and-set): wait, never mint a second
                    holder = exc.body.get("holder") if isinstance(exc.body, Mapping) else None
                    return Held(holder if isinstance(holder, Mapping) else {})
                raise
            self._process_session = process
            return bound
        return None

    def _recover_lapse(self) -> bool:
        """A process-owned token ran out (a sleep over its life) and a refresh needs a live token. Start the same
        identity again from this same process: the engine reads the same host, pid and ``startedAt`` as the holder,
        keeps the generation and answers a fresh token, with no token sent. When the engine will not (the identity
        was superseded, ended or reaped meanwhile) a new identity is bound in its place and listeners hear of it.
        An engine that cannot be reached leaves the lease lapsed for the next heartbeat. True when bound again."""
        facts = self._process_session
        assert facts is not None
        with self._lock:
            identity, generation = self.identity, self.generation
        if identity is None or generation is None:
            return False
        self._held_by = None
        try:
            # A release clears the holder without bumping the generation. A blind start would take back a
            # deliberately released seat. Apply the same session and holder checks as a process restart.
            client = self._engine()
            if facts.resumable and client.show(identity).get("kind") == "seat":
                view = self._resume_process(facts, may_create=self._creating())
            else:
                evidence = evidence_body(session_id=facts.session_id, lease="leased", client_version=self._version,
                                         **self._process_evidence())
                if facts.resumable:
                    view = client.bind_ephemeral_thread(identity, "start", generation, evidence)
                else:
                    view = client.bind(identity, "start", generation, evidence)
        except IdentityApiError as exc:
            if exc.status not in (404, 409):
                raise
            _log.warning("identity_lapse_not_recovered", identity=identity, error=str(exc))
            view = None
        if isinstance(view, Held):
            self._held_by = view.holder
            return False
        if view is None:
            with self._lock:
                self.identity = self.generation = self.token = self.token_expires_at = None
                self.superseded = False
            return self._bind_process()
        self._adopt_process_view(self._process_session, view)
        if not self._token_lapsed:
            _log.info("identity_lapse_recovered", identity=self.identity)
            if (self.identity, self.generation) == (identity, generation):  # _adopt notified a changed binding
                self._notify(identity)
        return not self._token_lapsed

    def _ready(self) -> bool:
        return not (self.identity is None or self._token_lapsed or self._live_token() is None or self._suspect)

    def suspect(self, held: str | None = None) -> None:
        """The engine refused a token of this lease on a read (RDR-268 Open Question 1) while the lease holds it live: its
        clock and the engine's differ. The next :meth:`ensure_live` or :meth:`tick` takes it as a lapse and starts the
        identity again, without waiting for a scheduled refresh. *held* is the token the refused request carried: a lease that
        holds another one by now was rebound since, and the refusal is about the old one. Process-owned leases only: a
        Claude-owned lease lapses on the engine's refusal of its own refresh (:meth:`_lapse`)."""
        if self._process_session is None:
            return
        with self._lock:
            if held is None or self.token == held:
                self._suspect = True

    def _take_suspect(self) -> None:
        """Turn a suspicion into the lapse :meth:`_recover_lapse` recovers, when the lease still holds a live token."""
        with self._lock:
            suspected, self._suspect = self._suspect, False
            if not suspected or self.identity is None or self._token_lapsed or self.superseded or self._closed:
                return
            self._token_lapsed = True
            identity = self.identity
        self._notify(None)
        _log.warning("identity_token_suspect", identity=identity, consequence="the engine refused the token; starting the identity again")

    def ensure_live(self) -> None:
        """Make a process-owned lease ready for a call: bind one that is not bound, recover one whose token lapsed.
        The work of a heartbeat, done now so a call after a sleep does not wait for the next one. A call that finds the
        lease unready tries at most once per :data:`ENSURE_RETRY_S`, and calls that arrive together share one attempt,
        so a run of calls against an engine that is down is not a run of connect attempts. A call outside
        :func:`resume_only` asks for the identity: from then on the lease may make one. A look that found nothing to take
        up sets no back-off, and one that failed sets a back-off for looks only (a look makes nothing, so its attempt does
        not stand for a call's): the first call after either is not made to wait."""
        asking = not _RESUME_ONLY.get()
        if asking:
            self._may_create = True
        if self._process_session is None or self.superseded or self._closed or self._ready():
            return
        with self._ensure_lock:
            if asking:
                self._may_create = True   # again: a look that held the lock may have taken it back
            waiting = self._clock() < self._ensure_retry_at and not (asking and self._retry_set_by_look)
            if self._closed or self._ready() or waiting:
                return
            suspected = self._suspect
            report = self.tick()
            # a lease taken for a suspect waits out the window even when it recovers: an engine that keeps refusing a fresh
            # token must not be asked to start the identity again at every prompt
            settled = self._ready() or report.nothing_to_take_up
            self._ensure_retry_at = self._clock() + ENSURE_RETRY_S if suspected or not settled else 0.0
            self._retry_set_by_look = not asking

    def _drop_own_pending(self) -> None:
        """A bound lease has no use for its process's pending file (a hook that gave up on the creation lock left one
        while this server was making the identity), and after a removal it would be bound from. The start time, a probe
        of the process, is read only when a file names this pid."""
        if not any(parse_pending_name(p)[0] == self._claude_pid for p in pending_files(self._idir)):
            return
        start = normalise_instant(self._procs.os_start(self._claude_pid))
        if start is not None:
            delete_pending(pending_path(self._idir, self._claude_pid, epoch_seconds(start)))

    def _pending_bind(self) -> bool:
        """Bind from the hook's pending file, when it names exactly this Claude process (pid and OS start time) and the
        session the registry has now. A file of an earlier session of the process is dropped: the hook of the session
        that replaced it spoke later."""
        entry = read_registry_entry(self._claude_pid, self._procs.sessions_dir)
        if entry is None or entry.started_at is None:
            return False
        start = normalise_instant(self._procs.os_start(self._claude_pid))
        if start is None:
            return False
        found = take_pending(self._idir, self._claude_pid, epoch_seconds(start))
        if found is None:
            return False
        path, pending = found
        if entry.session_id and pending.session_id != entry.session_id:
            _log.info("identity_pending_stale", pending_session=pending.session_id, session_id=entry.session_id)
            discard_pending(path, pending)
            return False
        facts = LaunchFacts(source=pending.source, session_id=pending.session_id, host=self._procs.host,
                            claude_pid=self._claude_pid, proc_start=start, client_version=self._version,
                            seat=pending.seat, name=pending.name, pane=pending.pane)
        facts.with_registry(entry)
        outcome = self._binder().bind(facts)
        if outcome.action == "unbound":
            _log.warning("identity_pending_bind_failed", notices=outcome.notices)
            if outcome.row == "engine_unavailable":
                self._drop_engine()    # a local engine comes back on another port: resolve it again next heartbeat
            return False  # kept: the next heartbeat retries
        discard_pending(path, pending)
        return self._adopt_outcome(outcome, "identity_pending_bind")

    def _binder(self) -> SessionBinder:
        """The policy table as this server may run it: with the data credential's events only."""
        return SessionBinder(client=self._engine(), procs=self._procs, identity_dir=self._idir, allow_privileged=False,
                             clock=self._clock, sleep=self._sleep)

    def _adopt_outcome(self, outcome: BindOutcome, event: str) -> bool:
        """Take up what a bind of this server's wrote into the token file."""
        for notice in outcome.notices:
            _log.info(f"{event}_notice", notice=notice)
        record = read_token_file(outcome.token_file) if outcome.token_file is not None else None
        if record is not None:
            self._adopt(record)
        _log.info(event, identity=outcome.identity, row=outcome.row, generation=outcome.generation)
        return record is not None

    # ── shutdown ────────────────────────────────────────────────────────────

    def release_identity(self) -> str:
        """One attempt to let go of this lease's ephemeral identity while the process keeps running (RDR-268 Step 8, Sam
        2026-12-18): ``release`` with this process as the holder, and, for a data credential, the lease's own live token (the
        tenant credential, a local install's client, is the trust boundary and sends none). Answers :data:`RELEASED` when the
        engine freed it or this lease holds nothing to free, :data:`RETRY` when asking again later may free it (an engine that
        cannot be reached, a 5xx, 408 or 429, a token that is gone: the lease is marked lapsed, and the next :meth:`tick` starts the identity
        again with a fresh one), and :data:`REFUSED` for any other answer (an engine before the route, 403 for a promoted
        seat, 409 held, a superseded generation): the identity stays open and held by this process. The request is bounded by
        :data:`RELEASE_SEND_TIMEOUT_S` a phase. Serialised with :meth:`tick` and :meth:`shutdown`; never raises."""
        with self._tick_lock:
            with self._lock:
                identity, generation, superseded = self.identity, self.generation, self.superseded
            if self._closed:
                return REFUSED                         # shut down already (the process is leaving): nothing to ask for
            if identity is None or generation is None or superseded:
                return RELEASED                        # holds nothing, or another process holds it now: nothing to free
            token = self._live_token()
            try:
                client = self._engine()
                if token is None and getattr(client, "scope", SCOPE_DATA) == SCOPE_DATA:
                    with self._lock:
                        self._token_lapsed = True      # nothing to prove the holder with: the next tick starts it again
                    _log.info("identity_release_retry", identity=identity, reason="no live token to prove the holder")
                    return RETRY
                facts = self._process_session
                if facts is None or not facts.resumable:
                    return REFUSED
                evidence = evidence_body(session_id=facts.session_id, client_version=self._version, **self._process_evidence())
                client.bind_ephemeral_thread(identity, "release", generation, evidence, token=token,
                                             timeout=RELEASE_SEND_TIMEOUT_S)
            except IdentityUnavailableError as exc:
                self._drop_engine()                    # the endpoint may have moved: resolve it again next time
                _log.info("identity_release_retry", identity=identity, error=str(exc))
                return RETRY
            except IdentityApiError as exc:
                if token_contract.is_stale_generation(exc.status, exc.code):
                    self._superseded(exc, identity, generation)
                    return RELEASED                    # another process holds it now: nothing of this lease's to free
                if exc.status == 409 and exc.code in ("not_held", "identity_not_held"):
                    return RELEASED                    # nobody holds it: it is free already
                if self._drop_removed(exc, identity, generation):
                    return RELEASED                    # there is no identity left to free
                if exc.status == 401:
                    # A removed identity's token went with it, so the call that carries it is answered a bare 401 like any
                    # refused credential (the engine does not say which). The record says whether there is one to free.
                    try:
                        self._engine().show(identity)
                    except IdentityApiError as record:
                        if self._drop_removed(record, identity, generation):
                            return RELEASED
                        if record.status >= 500 or record.status in TRANSIENT_STATUSES:
                            return RETRY               # the read gave no answer either way
                    except IdentityUnavailableError:
                        return RETRY
                if exc.status >= 500 or exc.status in TRANSIENT_STATUSES or self._lapse(exc, identity, token):
                    _log.info("identity_release_retry", identity=identity, error=str(exc))
                    return RETRY
                if exc.status == 401:
                    _log.warning("identity_release_refused", identity=identity, error=str(exc), consequence=(
                        "not released: the engine refused the credential or the token, and does not say which"))
                else:
                    _log.info("identity_release_refused", identity=identity, error=str(exc),
                              consequence="the identity stays open and held by this process until it exits")
                return REFUSED
            except Exception as exc:  # noqa: BLE001 — never raises: an unforeseen failure is not retried for ever
                _log.warning("identity_release_failed", identity=identity, error=f"{type(exc).__name__}: {exc}")
                return REFUSED
        _log.info("identity_released", identity=identity)
        return RELEASED

    def _notify(self, identity: str | None) -> None:
        """Tell the listeners of this lease's scope, unless a lease of the scope built later has bound since; a bind
        (an identity, not None) makes this lease the scope's owner when it is newer than the current one."""
        scope = self._notify_scope
        if scope is None:
            _notify_identity(identity, None)
            return
        with _SCOPE_LOCK:
            current = _SCOPE_OWNERS.get(scope)
            if current is not None and current is not self and current._scope_order > self._scope_order:
                _log.info("identity_notify_from_replaced_lease_dropped", scope=scope, identity=identity)
                return
            if identity is not None and (current is None or current._scope_order < self._scope_order):
                _SCOPE_OWNERS[scope] = self
            _notify_identity(identity, scope)

    def _release_scope(self) -> None:
        if self._notify_scope is not None:
            with _SCOPE_LOCK:
                if _SCOPE_OWNERS.get(self._notify_scope) is self:
                    del _SCOPE_OWNERS[self._notify_scope]

    def shutdown(self, *, wait_for_claude: bool = True) -> None:
        """A clean exit: append ``end`` with the expected generation and delete the token file. Done only when the
        Claude process is gone: a server shutting down under a live Claude (a ``/mcp`` reconnect) leaves the
        binding and the file for its successor, which has no hook to bind it again. A server that stopped writing
        because it was superseded sends nothing. A resumable lease leaves its identity open: a process exit does, and
        a thread let go while the process runs is released first by :meth:`release_identity`. Best effort and never raises."""
        got = self._tick_lock.acquire(timeout=1.0)        # a heartbeat stuck in a call must not hold the exit hostage
        try:
            if self._process_session is None and wait_for_claude:
                deadline = self._clock() + CLAUDE_EXIT_WAIT_S
                while self._procs.alive(self._claude_pid) and self._clock() < deadline:
                    self._sleep(0.1)
            if self._process_session is None and self._procs.alive(self._claude_pid):
                return
            with self._lock:
                identity, generation, superseded = self.identity, self.generation, self.superseded
            keep_open = self._process_session is not None and self._process_session.resumable
            if identity is not None and generation is not None and not superseded and not keep_open:
                try:
                    self._engine().bind(identity, "end", generation,
                                        evidence_body(client_version=self._version, **self._process_evidence()))
                except IdentityApiError as exc:
                    _log.info("identity_end_refused", identity=identity, error=str(exc))
            path = self.token_path()
            if path is not None:
                delete_token_file(path)
            elif self._process_session is None:
                for stale in self._idir.glob(f"{self._claude_pid}.*.token"):
                    delete_token_file(stale)
        except Exception as exc:  # noqa: BLE001 — shutdown is best effort
            _log.warning("identity_shutdown_failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            if self._process_session is not None:
                self._closed = True
                self._token_lapsed = True
                self._notify(None)
                self._release_scope()
            self._drop_engine()
            if got:
                self._tick_lock.release()


# ── the process's one lease ─────────────────────────────────────────────────

_LEASE: IdentityLease | None = None


def add_change_listener(listener: Callable[[str], None]) -> Callable[[], None]:
    """Call *listener* with the new identity id whenever a heartbeat or a handoff marker adopts another identity than
    the lease held (a cross-seat ``/resume``, a take-over, the first bind of an unbound server). Built on the one
    notifier, :func:`add_identity_listener`'s list, filtered to identity moves: a generation change of the same
    identity, and the identity already held when this is called, do not call it. It runs on the thread that adopted,
    outside the lease's lock, and an exception in it is logged and dropped. Returns the function that removes it.
    The aura loader listens (RDR-252)."""
    last: list[str | None] = [getattr(_LEASE, "identity", None)]

    def on_identity(identity: str | None) -> None:
        if identity and identity != last[0]:
            last[0] = identity
            listener(identity)

    _IDENTITY_LISTENERS.append(on_identity)

    def remove() -> None:
        with contextlib.suppress(ValueError):
            _IDENTITY_LISTENERS.remove(on_identity)

    return remove


_THREAD: threading.Thread | None = None
_STOP = threading.Event()
_GUARD = threading.Lock()


def _session_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


_STARTED_LAST: list[int] = [0]
_STARTED_LOCK = threading.Lock()
_STARTED_BY_SESSION: dict[str, int] = {}


def started_at_for(session_id: str) -> int:
    """The ``started_at`` this process presents as the holder of *session_id*: one no other session of the process shares,
    and the same for every lease this process makes for the session. The engine reads host, pid and ``started_at`` as one
    holder, so a thread let go for the cap and let back in is this process again, not a rival for its own identity."""
    with _STARTED_LOCK:
        if (known := _STARTED_BY_SESSION.get(session_id)) is not None:
            return known
        started = max(time.time_ns() // 1_000_000, _STARTED_LAST[0] + 1)
        _STARTED_LAST[0] = started
        _STARTED_BY_SESSION[session_id] = started
    return started


def process_session(host: str, session_id: str, *, name: str, resumable: bool = False) -> ProcessSession | None:
    """This process as the holder of a host session: its pid and OS start time, and a ``started_at`` no other session of
    this process shares (the engine reads host, pid and ``started_at`` as one holder). None when the OS will not say when
    the process started."""
    pid = os.getpid()
    procs = Processes()
    start = procs.os_start(pid)
    if not start:
        _log.warning("identity_mcp_start_unknown")
        return None
    return ProcessSession(session_id=session_id, host=procs.host, pid=pid, started_at=started_at_for(session_id), proc_start=start,
                          name=name, resumable=resumable)


def start() -> IdentityLease | None:
    """Start the thread for a Claude ancestor or a standalone MCP process that explicitly opts in.
    No lease when neither applies, or identity is switched off with ``NX_IDENTITY_LEASE=0`` or ``NX_IDENTITY_BIND=0``."""
    global _LEASE, _THREAD
    with _GUARD:
        if _LEASE is not None:
            return _LEASE
        if os.environ.get("NX_IDENTITY_LEASE", "1") == "0" or (os.environ.get("NX_IDENTITY_BIND") or "").strip() == "0":
            return None  # NX_IDENTITY_BIND=0 is the one switch the SessionStart hook honours too (nexus.hooks.identity_bind)
        from nexus import config as _nx_config  # noqa: PLC0415 — deferred: server start cost; a module attribute so a patched config dir reaches it
        from importlib.metadata import PackageNotFoundError, version as _dist_version  # noqa: PLC0415
        from nexus.session import _command_name_of, find_immediate_claude_pid  # noqa: PLC0415

        host = os.environ.get("NX_MCP_HOST", "").strip()
        process = None
        version = _conexus_version(PackageNotFoundError, _dist_version)
        if host:
            if os.environ.get("NX_IDENTITY_TOKEN", "").strip():
                return None  # delegated child
            sid = os.environ.get("NX_SESSION_ID", "").strip()
            if not sid and host == "codex":
                return None  # a Codex server binds each thread from _meta.threadId (thread_identity); no process session
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", host) or not _session_uuid(sid):
                _log.warning("identity_invalid_mcp_session")
                return None
            process = process_session(host, sid, name=f"{host}-{sid[:8]}")
            if process is None:
                return None
        else:
            pid = find_immediate_claude_pid(start_pid=os.getpid())
            if pid <= 0 or not _command_name_of(pid).lower().startswith("claude"):
                return None
        lease = IdentityLease(client_factory=IdentityClient.from_config, config_dir=_nx_config.nexus_config_dir(),
                              claude_pid=None if process else pid, process_session=process,
                              client_version=version, close_client=True)
        _STOP.clear()
        from nexus.identity import token_header  # noqa: PLC0415 — deferred: server start cost

        from nexus.mcp import thread_identity  # noqa: PLC0415 — deferred: only a Codex host installs thread identities

        token_header.set_lease_owner(
            True, process_record=thread_identity.dispatch(lease.process_record if process else None))
        _THREAD = threading.Thread(target=_run, args=(lease,), name="nx-identity-lease", daemon=True)
        _LEASE = lease
        _THREAD.start()
        return lease


def _run(lease: IdentityLease) -> None:
    if lease._process_session is not None:
        lease.tick()
    while not _STOP.wait(THREAD_POLL_S):
        if lease.due():
            lease.tick()


def adopt_marker(*, identity: str | None, generation: int | None, token_file: str | None) -> bool:
    """Called by the T1 handoff watcher for a marker that carries an identity. False when no lease runs."""
    lease = _LEASE
    return lease.adopt_marker(identity=identity, generation=generation, token_file=token_file) if lease else False


def shutdown() -> None:
    """Stop the thread and end the binding (:meth:`IdentityLease.shutdown`). Idempotent."""
    global _LEASE, _THREAD
    with _GUARD:
        lease, _LEASE = _LEASE, None
        thread, _THREAD = _THREAD, None
    _STOP.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.0)
    from nexus.mcp import thread_identity  # noqa: PLC0415 — deferred: only a Codex host installs thread identities

    thread_identity.shutdown()
    if lease is not None:
        lease.shutdown()
        from nexus.identity import token_header  # noqa: PLC0415

        token_header.set_lease_owner(False)


# ── The server's three call sites (mcp/core.py calls these and holds no identity logic of its own) ──────────────────


def start_safely() -> None:
    """The server's start path: :func:`start`, where a failure never costs the server (identity is additive)."""
    try:
        start()
    except Exception as exc:  # noqa: BLE001 - identity is additive; the server must start without it
        _log.warning("identity_lease_start_failed", error=str(exc))


async def follow_marker(marker: Any, log: Any) -> None:
    """The T1 handoff watcher found a marker: when the hook bound an identity (a /resume switch, a /clear), follow it,
    independent of the session id, which may be unchanged. The marker's token-file read stays off the event loop; a
    marker that cannot be followed is covered by the heartbeat's re-read."""
    if marker.identity is None:
        return
    try:
        await asyncio.to_thread(adopt_marker, identity=marker.identity, generation=marker.generation,
                                token_file=marker.token_file)
    except Exception as exc:  # noqa: BLE001 - the heartbeat's re-read covers a marker that could not be followed
        log.warning("identity_marker_adopt_failed", error=str(exc))


#: The exit path's identity shutdown (an ``end`` once the Claude process has exited, the token file's delete) has its
#: own thread and its own budget: it waits up to 1.5 s for Claude to exit before it decides, which the name release's
#: shared 3 s deadline cannot also hold.
SHUTDOWN_BUDGET_S: float = 5.0
_SHUTDOWN_THREAD: threading.Thread | None = None
_SHUTDOWN_DEADLINE: float = 0.0


def _shutdown_safely() -> None:
    try:
        shutdown()
    except Exception as exc:  # noqa: BLE001 - best-effort on exit; the binding lapses by lease, as a crash's does
        _log.warning("identity_shutdown_on_exit_failed", error=str(exc))


def start_shutdown() -> None:
    """Start the exit path's identity shutdown on its own thread. Idempotent while one runs; never blocks the exit."""
    global _SHUTDOWN_THREAD, _SHUTDOWN_DEADLINE
    running = _SHUTDOWN_THREAD
    if running is not None and running.is_alive():
        return
    thread = threading.Thread(target=_shutdown_safely, name="nx-mcp-identity-shutdown", daemon=True)
    try:
        thread.start()
    except Exception as exc:  # noqa: BLE001 - never block the exit
        _log.warning("identity_shutdown_on_exit_not_started", error=str(exc))
        return
    _SHUTDOWN_DEADLINE = time.monotonic() + SHUTDOWN_BUDGET_S
    _SHUTDOWN_THREAD = thread


def await_shutdown() -> None:
    """Wait for the exit path's identity shutdown until its own deadline, then give up."""
    thread = _SHUTDOWN_THREAD
    if thread is not None:
        thread.join(max(0.0, _SHUTDOWN_DEADLINE - time.monotonic()))


def current() -> IdentityLease | None:
    return _LEASE


def renewed_identity() -> str:
    """The identity this server's Claude-owned lease holds and renews, or ``""``. It stands after the token has run
    out, while the lease takes it up again: the identity exists as long as its renewal is taken.
    The lease drops it when the engine says it has none, and does not name it once a renewal is answered ``not_held``."""
    lease = _LEASE
    if lease is None or lease._process_session is not None or not lease.bound or lease._not_held:
        return ""
    return lease.identity or ""


def _conexus_version(missing: type[Exception], read: Callable[[str], str]) -> str:
    """The installed conexus version, ``unknown`` in a bare source tree. Read through importlib.metadata,
    not nexus.db.client_identity, which only an HTTP sender may import (tests/test_z0o2p24_client_version_header.py)."""
    try:
        return read("conexus")
    except missing:
        return "unknown"
