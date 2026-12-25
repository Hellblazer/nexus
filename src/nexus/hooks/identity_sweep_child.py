# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""SessionStart's host identity sweep, run detached from the hook (nexus-fban1).

The sweep reports every holder on this host whose process has exited, one request each. Run inside the hook it outlasted
the hook's 40 s timeout on a host with many old bindings, so :func:`spawn` starts it as a child and the hook returns at
once. The child reads the token file the bind wrote (a data credential records ``gone`` through its token), sends its
verdicts under :data:`~nexus.identity.sweep.SWEEP_BUDGET_S`, cleans the local token and pending files, and logs
``identity_sweep_done`` with its counts.

One sweep runs at a time on a machine's identity directory: a child that finds another one's lock (:data:`LOCK_NAME`)
logs ``identity_sweep_skipped`` and exits.

Stdlib only at module scope: SessionStart imports this module on every start.
"""
from __future__ import annotations

import os
import random
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Set to 1 to start no child (tests, and an operator who wants the bindings left as they are).
DISABLE_ENV = "NX_IDENTITY_SWEEP_DISABLED"

#: The child's timeout for one engine request. The listing grows with the host's bindings (1.1 s for 945 rows on
#: 2026-12-24) and nothing waits on the child, so it is far longer than the hook's own 5 s.
REQUEST_TIMEOUT_S: float = 30.0

#: POSIX: the child ends itself after this many seconds past its sweep budget, whatever it is blocked on. Windows relies on
#: the request timeouts.
ALARM_MARGIN_S: int = 90

#: The single-flight lock in the identity directory: it holds the sweeping child's pid. It counts while that process runs
#: and the file is no older than a child can live (the budget plus :data:`ALARM_MARGIN_S`).
LOCK_NAME = "sweep.lock"


@dataclass(frozen=True)
class SweepRequest:
    """What a sweep needs from the bind that asks for it: the identity directory, the calling Claude process (whose own
    binding is skipped) and the token file the bind wrote, when it wrote one."""

    identity_dir: Path
    claude_pid: int
    started_at: int | None
    token_file: Path | None


def spawn(request: SweepRequest) -> bool:
    """Start the sweep child for *request* and return at once; True when one started. Never raises, never waits."""
    if os.environ.get(DISABLE_ENV, "") == "1":
        return False
    try:
        from nexus.hooks.work_reap_child import spawn_detached  # noqa: PLC0415 — stdlib-only, deferred to the spawn

        return spawn_detached(
            "nexus.hooks.identity_sweep_child", os.path.abspath(request.identity_dir), str(request.claude_pid),
            "" if request.started_at is None else str(request.started_at),
            "" if request.token_file is None else os.path.abspath(request.token_file))
    except Exception:  # noqa: BLE001 — a sweep never costs the session start anything
        return False


def _log() -> Any:
    import structlog  # noqa: PLC0415 — deferred: the hook imports this module

    return structlog.get_logger("nexus.hooks.identity_sweep")


def run_sweep(engine: Any, procs: Any, request: SweepRequest, *, now: Callable[[], float] = time.time,
              budget: Any = None, start_at: Callable[[int], int] | None = None) -> Any:
    """The sweep itself: report the gone holders on this host, the main and the delegated ones, and remove the local files
    of the gone. Returns the :class:`~nexus.identity.sweep.SweepReport`, or None when the sweep did not get one. *now*,
    *budget* and *start_at* are seams: by default the wall clock, a fresh :data:`~nexus.identity.sweep.SWEEP_BUDGET_S`
    budget on the monotonic clock, and a random first row. Never raises."""
    from nexus.identity.delegated import clean_delegated_files, clean_delegated_tmp, sweep_delegated  # noqa: PLC0415
    from nexus.identity.sweep import (  # noqa: PLC0415
        SWEEP_BUDGET_S, Budget, clean_local_files, live_token, stop_reason, sweep_host,
    )

    started = time.monotonic()
    log = _bound_log(request)
    budget = budget if budget is not None else Budget(SWEEP_BUDGET_S)
    directory = request.identity_dir
    report = None
    try:
        host = procs.host
        # A data credential records a gone verdict through the live token the bind wrote (Sam 2026-12-08, ask
        # i256-gone-scope option 1); a tenant credential drops it, and the sweep's own 403 handling covers an engine
        # that does not admit the data credential.
        token = live_token(request.token_file, now=now())
        report = sweep_host(engine, procs, host=host, own=(request.claude_pid, request.started_at),
                            identity_dir=directory, token=token, budget=budget, now=now,
                            start_at=start_at if start_at is not None else random.randrange, log=log)
        clean_local_files(directory, procs, host=host, own_token=request.token_file, report=report)
        # Step 4 (nexus-hczdo.1.5): a delegated identity's holder is its dispatcher process; a dead one is recorded
        # gone here, and the token files it left in identity/delegated/ are removed.
        # A sweep that ended on a 403 (a credential that may not report gone) deletes no token file (RDR "Retention").
        if not report.forbidden:   # an unreachable engine is sent nothing here either: every id is then owed
            sweep_delegated(engine, procs, report.delegated_views, host=host, report=report, identity_dir=directory,
                            token=token, budget=budget, now=now, log=log)
        if report.forbidden:
            # The sweep ended before it finished and cleaned nothing: say why, so it does not end silently.
            log.info("identity_sweep_stopped", stale_token=report.stale_token, status=report.stop_status,
                        code=report.stop_code, reason=stop_reason(report))
        else:
            clean_delegated_files(directory, procs, host=host, keep=frozenset(report.unrecorded))
            clean_delegated_tmp(directory)
    except Exception as exc:  # noqa: BLE001 — the sweep is housekeeping; the bind already stands
        log.warning("identity_sweep_failed", error=f"{type(exc).__name__}: {exc}")
    if report is not None:
        # One line per sweep, so a slow one is a count in hook.log, not a guess.
        log.info("identity_sweep_done", listed=report.listed, checked=report.checked,
                    already_gone=len(report.already_gone), gone_calls=report.gone_calls,
                    recorded_gone=len(report.recorded_gone), skipped_rebound=report.skipped_rebound,
                    skipped_reserved=report.skipped_reserved, skipped_not_lapsed=report.skipped_not_lapsed,
                    failed=len(report.failed), budget_exhausted=report.budget_exhausted, forbidden=report.forbidden,
                    unreachable=report.unreachable is not None,
                    elapsed_ms=int((time.monotonic() - started) * 1000))
    return report


def _bound_log(request: SweepRequest) -> Any:
    """The logger of one sweep: every line names the Claude process that asked for it and the process that ran it."""
    return _log().bind(claude_pid=request.claude_pid, pid=os.getpid())


def _take_lock(identity_dir: Path, log: Any) -> tuple[bool, int | None]:
    """Take the single-flight lock. ``(True, None)`` when this process holds it, or when no lock can be written at all
    (a sweep run twice costs only repeat verdicts the engine ignores; none at all would leave the bindings);
    ``(False, pid)`` when a sweep holds it, the pid None while its holder has not written it yet. A lock whose process is
    gone, or older than any sweep can live (the pid was given to another process), is replaced."""
    from nexus._winsec import make_user_dir, open_private  # noqa: PLC0415 — child process only
    from nexus.daemon.service_registry import pid_alive  # noqa: PLC0415 — child process only
    from nexus.identity.sweep import SWEEP_BUDGET_S  # noqa: PLC0415 — child process only

    path = identity_dir / LOCK_NAME
    for _ in range(2):
        try:
            make_user_dir(identity_dir)
            fd = open_private(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                young = time.time() - path.stat().st_mtime <= SWEEP_BUDGET_S + ALARM_MARGIN_S
                text = path.read_text(encoding="utf-8", errors="replace").strip()   # a corrupt lock ages out too
                holder = int(text) if text.isdecimal() else None
                if young and (holder is None or pid_alive(holder)):
                    return False, holder
                path.unlink()
            except OSError:
                pass   # released, or replaced, between the two reads: try once more
            continue
        except OSError as exc:
            log.warning("identity_sweep_lock_unavailable", error=f"{type(exc).__name__}: {exc}")
            return True, None
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        return True, None
    return False, None


def _release_lock(identity_dir: Path) -> None:
    """Remove the lock this process holds; another holder's is left."""
    path = identity_dir / LOCK_NAME
    try:
        if path.read_text(encoding="utf-8", errors="replace").strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


def sweep_once(request: SweepRequest) -> int:
    """Take the lock, open an engine client, sweep, close it. 0 when the sweep ran or another one is running, 1 when
    there is no engine to talk to."""
    from nexus.identity.bind_client import IdentityClient  # noqa: PLC0415 — child process only
    from nexus.identity.holder import Processes  # noqa: PLC0415 — child process only

    log = _bound_log(request)
    taken, holder = _take_lock(request.identity_dir, log)
    if not taken:
        log.info("identity_sweep_skipped", holder_pid=holder)
        return 0
    try:
        try:
            engine = IdentityClient.from_config(timeout=REQUEST_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 — no engine: the bindings wait for the next start
            log.warning("identity_sweep_failed", error=f"{type(exc).__name__}: {exc}")
            return 1
        try:
            run_sweep(engine, Processes(), request)
        finally:
            engine.close()
    finally:
        _release_lock(request.identity_dir)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        return 2
    directory, claude_pid, started_at, token_file = argv
    request = SweepRequest(identity_dir=Path(directory), claude_pid=int(claude_pid),
                           started_at=int(started_at) if started_at else None,
                           token_file=Path(token_file) if token_file else None)
    try:
        from nexus._hook_runtime._io import configure_hook_logging  # noqa: PLC0415 — child process only

        configure_hook_logging()
    except Exception:  # noqa: BLE001 — no log file, still sweep
        pass
    from nexus.identity.sweep import SWEEP_BUDGET_S  # noqa: PLC0415 — child process only

    if hasattr(signal, "alarm"):
        signal.alarm(int(SWEEP_BUDGET_S) + ALARM_MARGIN_S)
    _bound_log(request).info("identity_sweep_started")
    return sweep_once(request)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
