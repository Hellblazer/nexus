# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The SessionStart sweep and the local file cleanup that rides it (RDR-253 "Binding", "Retention").

At every SessionStart, after its own bind or rebind, the hook lists the live, lapsed and ``unleased`` bindings on
its host, skips its own process's binding and every delegated identity here (a delegated identity is renewed by the
``nx`` dispatcher and has no registry file; its dispatcher process is checked by :mod:`nexus.identity.delegated`),
runs the holder check on the rest and reports the gone ones to the engine's ``gone`` route, so a crashed session's identity is recorded as gone even if its seat is
never claimed again. The engine accepts a verdict only when it names the identity's current holder under the
generation the sweep read, so a binding that was rebound since is left alone: its answer is a 409 and the sweep
counts it as skipped, never as an error.

Local files the hook owns the cleanup of: the token files of processes the holder check finds gone, and the
pending files whose process is not running or whose start time differs.

SessionStart does not wait for the sweep (nexus-fban1): it runs in a detached child
(:mod:`nexus.hooks.identity_sweep_child`). Its cost is bounded however many bindings the host has piled up. A holder the
engine has already recorded gone (its view carries ``gone_at``) is not reported again: an engine may keep listing it, and
on 2026-12-24 the dev Mac's listing held 643 such rows among 945, each one a round trip on every start that held a live
token. A holder still inside its reservation is not sent either, when the reservation binds the credential. The child's
``gone`` calls stop at :data:`SWEEP_BUDGET_S`, and it starts at a random row, so rows the engine keeps refusing cannot use
every sweep's budget ahead of the others.
"""
from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog

from nexus.identity import token_contract
from nexus.identity.bind_client import (
    GONE_NOT_LAPSED, GONE_ROW, GONE_STALE, GONE_STOP, GONE_WAIT, SCOPE_DATA, IdentityApiError, gone_kwargs, gone_refusal,
    gone_token_sent,
    IdentityUnavailableError,
)
from nexus.identity.hostname import bindings_here
from nexus.identity.holder import GONE, Processes, check_holder, epoch_seconds, holder_process
from nexus.identity.pending import remove_stale
from nexus.identity.token_file import (
    delete_token_file, parse_lock_name, parse_token_name, read_token_file, token_files, token_path,
)

#: A temp file this old is a crashed writer's.
TMP_MAX_AGE_S: float = 600.0

#: The time SessionStart's detached sweep may spend sending ``gone`` verdicts (the main and the delegated sweep together), a
#: safety limit that nothing waits on. The dev Mac's backlog of 916 verdicts measured 87.6 s on 2026-12-24 (nexus-fban1),
#: so 120 s clears a backlog of that size in one run; a larger one is finished by later starts.
SWEEP_BUDGET_S: float = 120.0


def already_recorded_gone(view: Mapping[str, Any]) -> bool:
    """Whether the engine has already recorded this binding's holder gone: a ``gone_at`` on a binding that is not live.
    A rebind makes the row live again under a new holder, so a live row is always judged."""
    return bool(view.get("gone_at")) and view.get("state") != "live"


class Budget:
    """The time one sweep may spend sending ``gone``, counted from the first :meth:`start` on a monotonic clock. The
    sweep starts it when the listing has returned, and the delegated sweep shares it."""

    def __init__(self, seconds: float, clock: Callable[[], float] | None = None) -> None:
        self.seconds = seconds
        self._clock = clock if clock is not None else time.monotonic
        self._deadline: float | None = None

    def start(self) -> None:
        if self._deadline is None:
            self._deadline = self._clock() + self.seconds

    def spent(self) -> bool:
        return self._deadline is not None and self._clock() >= self._deadline


def still_reserved(client: Any, view: Mapping[str, Any], *, now: float) -> bool:
    """Whether the engine would refuse a ``gone`` for *view* as still reserved, so none is worth sending. The reservation
    binds the data credential's ``gone`` alone, and not for an unleased holder (RDR-253); a view or a client that does not
    say is sent to the engine, which decides."""
    until = view.get("reserved_until")
    if getattr(client, "scope", None) != SCOPE_DATA or view.get("lease") == "unleased" or not isinstance(until, str):
        return False
    try:
        return datetime.fromisoformat(until.replace("Z", "+00:00")).timestamp() > now
    except ValueError:
        return False


_log = structlog.get_logger(__name__)


@dataclass
class SweepReport:
    """What one sweep did. ``checked`` counts the bindings the holder check ran on."""

    listed: int = 0
    checked: int = 0
    recorded_gone: list[str] = field(default_factory=list)
    skipped_own: int = 0
    skipped_delegated: int = 0
    #: the delegated bindings the sweep listed and skipped, for :func:`nexus.identity.delegated.sweep_delegated`
    delegated_views: list[Any] = field(default_factory=list)
    skipped_rebound: int = 0
    #: lapsed holders a data credential's ``gone`` refused because the 10-minute reservation had not passed (or the lease
    #: had not lapsed): a later sweep records them
    skipped_reserved: int = 0
    #: leased holders a data credential's ``gone`` refused as not lapsed (``409 not_lapsed``): their lease is still running
    #: (an ``unleased`` holder never lapses and is recorded on the sweep's own judgement that its process is absent)
    skipped_not_lapsed: int = 0
    #: the sweep ended because the calling session's own identity token is stale (409 ``generation_superseded`` or
    #: ``identity_not_held``, or a 401 for an expired token); ``forbidden`` is set with it
    stale_token: bool = False
    #: the engine's answer that ended the sweep (``forbidden`` is set with it): its status and error code
    stop_status: int | None = None
    stop_code: str | None = None
    running: int = 0
    unknown: int = 0
    other_host: int = 0
    forbidden: bool = False
    swept: bool = False
    #: identity id -> (pid, started_at) of every binding the sweep listed, so cleanup knows who the engine still has
    holders: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    unjudged_other_registry: int = 0
    #: identities whose ``gone`` the engine refused with an error other than 403/409; the sweep went on past each
    failed: list[str] = field(default_factory=list)
    #: listed identities whose holder the engine had already recorded gone: no ``gone`` was sent for them
    already_gone: list[str] = field(default_factory=list)
    #: the ``gone`` requests this sweep sent (the main and the delegated sweep)
    gone_calls: int = 0
    #: the sweep's budget ran out with holders left to report
    budget_exhausted: bool = False
    #: listed identities whose holder the sweep found gone and whose verdict is still owed: not sent (the budget, the
    #: reservation, an engine that stopped answering) or refused for now. Their token files are kept
    unrecorded: list[str] = field(default_factory=list)
    #: the error of the ``gone`` call that got no answer; nothing is sent after it
    unreachable: str | None = None
    token_files_removed: list[str] = field(default_factory=list)
    tmp_files_removed: list[str] = field(default_factory=list)
    pending_files_removed: list[str] = field(default_factory=list)


def live_token(path: Path | None, *, now: float | None = None) -> str | None:
    """The live identity token in the token file at *path*, or None: no path, no file, or a token past its expiry.
    The data credential's ``gone`` carries it (:meth:`~nexus.identity.bind_client.IdentityClient.gone`)."""
    record = read_token_file(path) if path is not None else None
    if record is None or not token_contract.usable(record.token, record.expires_at, now=now):
        return None
    return record.token


def stop_reason(report: SweepReport) -> str:
    """Why a sweep that ended on a refusal ended, by the cause the engine named."""
    if report.stale_token:
        return "the session's own identity token is stale"
    if report.stop_code == "identity_token_required":
        return "the data credential sent no identity token, which the engine requires for a gone verdict"
    if report.stop_status == 403 and report.stop_code == "forbidden":
        return "the engine does not admit gone verdicts from this credential (an older engine, or a credential that may not)"
    return f"the engine refused a gone verdict with {report.stop_status} {report.stop_code}"


def sweep_host(client: Any, procs: Processes | Any, *, host: str, own: tuple[int, int | None] | None,
               identity_dir: Path, token: Any = None, budget: Budget | None = None,
               start_at: Callable[[int], int] | None = None, now: Callable[[], float] = time.time,
               log: Any = None) -> SweepReport:
    """Report the gone holders on *host* to ``gone``. *own* is ``(pid, started_at)`` of the calling process, whose
    binding is skipped. The token file of every holder whose verdict the engine answered is deleted too. A holder is judged only against the
    registry directory its own token file names (:func:`~nexus.identity.holder.check_holder`): one bound by a Claude
    under another ``CLAUDE_CONFIG_DIR`` is left alone, not reported gone. ``gone`` is the tenant credential's, or a data
    credential's with *token*, the live identity token of the calling session (Sam 2026-12-08, ask i256-gone-scope option
    1; ignored for a tenant credential): a 403 (no token, or an engine that does not admit the data credential) ends the
    sweep quietly (``forbidden``), it is not an error, and a lapsed holder still inside its reservation is counted
    (``skipped_reserved``) and left for a later sweep. Any other refusal of one row is logged and counted
    (``failed``) and the sweep goes on: one failing row does not stop the rest (RDR-253 Test Plan). A ``gone`` that gets
    no answer ends the sending: the row is ``failed``, ``unreachable`` holds the error, the rows after are judged and owed,
    and the report comes back. A listing that cannot be read raises.

    A binding the engine has already recorded gone (:func:`already_recorded_gone`) is counted in ``already_gone`` and
    sent nothing; :func:`clean_local_files`, which every caller runs after the sweep, removes its token file. One still
    inside its reservation (:func:`still_reserved`, on the wall clock *now*) is counted in ``skipped_reserved`` without a
    call. With a *budget*, started when the listing has returned, no ``gone`` is sent once it is spent and
    ``budget_exhausted`` is set; the rows after are still judged. *start_at* (given the number of rows) picks the row the
    sweep starts at, so that rows the engine keeps refusing do not come first on every run (nexus-fban1). *log* is the
    caller's bound logger for the failed rows; by default the module's."""
    log = log if log is not None else _log
    report = SweepReport()
    views = bindings_here(client, host, identity_dir=identity_dir)
    if budget is not None:
        budget.start()
    report.listed = len(views)
    report.swept = True
    for v in views:
        if isinstance(v.get("holder"), Mapping):
            report.holders[v["id"]] = (v["holder"].get("pid"), v["holder"].get("started_at"))
    first = start_at(len(views)) % len(views) if start_at is not None and views else 0
    for view in [*views[first:], *views[:first]]:
        holder = view.get("holder")
        if view.get("kind") == "delegated":
            report.skipped_delegated += 1
            report.delegated_views.append(view)
            continue
        if not isinstance(holder, Mapping):
            continue
        if own is not None and holder.get("pid") == own[0] and holder.get("started_at") == own[1]:
            report.skipped_own += 1
            continue
        if already_recorded_gone(view):
            report.already_gone.append(view["id"])
            continue
        report.checked += 1
        verdict = check_holder(holder, procs=procs, host=host, identity_dir=identity_dir)
        if verdict.state != GONE:
            if verdict.state == "running":
                report.running += 1
            elif verdict.state == "unknown":
                report.unknown += 1
                if "token file records" in verdict.reason or "no token file" in verdict.reason:
                    report.unjudged_other_registry += 1
            else:
                report.other_host += 1
            continue
        if still_reserved(client, view, now=now()):
            report.skipped_reserved += 1
            report.unrecorded.append(view["id"])
            continue
        if report.unreachable is not None:   # each further call would wait out its own timeout
            report.unrecorded.append(view["id"])
            continue
        if budget is not None and budget.spent():
            report.budget_exhausted = True
            report.unrecorded.append(view["id"])
            continue
        report.gone_calls += 1
        try:
            answer = client.gone(view["id"], int(view["generation"]), holder_process(holder), **gone_kwargs(token))
        except IdentityApiError as exc:
            refusal = gone_refusal(exc, token_sent=gone_token_sent(client, token))
            if refusal in (GONE_STOP, GONE_STALE):  # this credential may not report gone, or the session's token is stale
                report.forbidden = True
                report.stale_token = refusal == GONE_STALE
                report.stop_status, report.stop_code = exc.status, exc.code
                return report
            if refusal == GONE_WAIT:  # a lapsed holder inside its reservation: a later sweep records it
                report.skipped_reserved += 1
                report.unrecorded.append(view["id"])
                continue
            if refusal == GONE_NOT_LAPSED:  # a leased holder whose lease is running: not this credential's to record
                report.skipped_not_lapsed += 1
                report.unrecorded.append(view["id"])
                continue
            if refusal == GONE_ROW:  # rebound, or already recorded, since the read, or another host's: not ours to mark
                report.skipped_rebound += 1
                continue
            report.failed.append(view["id"])
            report.unrecorded.append(view["id"])
            log.warning("identity_sweep_gone_failed", identity=view["id"], status=exc.status, code=exc.code)
            continue
        except IdentityUnavailableError as exc:
            report.unreachable = str(exc)
            report.failed.append(view["id"])
            report.unrecorded.append(view["id"])
            log.warning("identity_sweep_gone_unanswered", identity=view["id"], error=str(exc))
            continue
        if answer.get("recorded"):
            report.recorded_gone.append(view["id"])
        if isinstance(holder.get("pid"), int) and isinstance(holder.get("started_at"), int):
            path = token_path(identity_dir, holder["pid"], holder["started_at"])
            if path.exists():
                delete_token_file(path)
                report.token_files_removed.append(path.name)
    return report


def clean_local_files(identity_dir: Path, procs: Processes | Any, *, host: str, own_token: Path | None = None,
                      report: SweepReport | None = None) -> SweepReport:
    """Delete token files of gone processes, the lock files a gone process left without one, and pending files that
    are stale. A token file the hook just wrote
    (*own_token*) is never touched. A token file is deleted only after this run's sweep (*report*, from
    :func:`sweep_host`) has dealt with its holder: the engine recorded the gone (now or before), or its listing does not
    name the file's process as the holder of the file's identity (it ended, was released or was taken over, or a newer
    engine leaves out a holder it already recorded gone). A run with no sweep, or a sweep the
    credential could not complete, deletes no token file: the file may be the only thing that names a live
    binding's registry directory."""
    rep = report if report is not None else SweepReport()
    for path in token_files(identity_dir):
        if own_token is not None and path == own_token:
            continue
        parsed = parse_token_name(path)
        if parsed is None:
            continue
        pid, started_at = parsed
        record = read_token_file(path)
        if record is None or not rep.swept or rep.forbidden:
            continue
        holder = {"host": (record.host if record.host else host), "pid": pid, "started_at": started_at,
                  "proc_start": record.proc_start}
        if check_holder(holder, procs=procs, host=host, identity_dir=identity_dir).state != GONE:
            continue
        still_listed = rep.holders.get(record.identity) == (pid, started_at)
        if record.identity in rep.recorded_gone or record.identity in rep.already_gone or not still_listed:
            delete_token_file(path)
            if path.name not in rep.token_files_removed:
                rep.token_files_removed.append(path.name)

    # lock files nothing else names: a bind that failed before it wrote its token file, a removed identity's file.
    # Only a process that is not running: a lock removed under a holder or a waiter would let a second writer in.
    try:
        entries = list(Path(identity_dir).iterdir())
    except OSError:
        entries = []
    for entry in entries:
        parsed_lock = parse_lock_name(entry)
        if parsed_lock is not None and not parsed_lock[1].exists() and not procs.alive(parsed_lock[0]):
            with contextlib.suppress(OSError):     # one file that cannot go (held open on Windows) leaves the rest to go
                entry.unlink()

    # temp files a crashed writer left (a token file's, a pending file's): nothing is mid-write for ten minutes
    for tmp in (e for e in entries if e.name.endswith(".tmp")):
        with contextlib.suppress(OSError):
            if time.time() - tmp.stat().st_mtime > TMP_MAX_AGE_S:
                tmp.unlink()
                rep.tmp_files_removed.append(tmp.name)

    def start_epoch(pid: int) -> int | None:
        started = procs.os_start(pid)
        return epoch_seconds(started) if started else None

    rep.pending_files_removed.extend(p.name for p in remove_stale(identity_dir, alive=procs.alive, os_start_epoch=start_epoch))
    return rep
