# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.

"""A ``subprocess.run`` whose ``timeout=`` actually bounds the call.

THE DEFECT THIS EXISTS FOR (nexus-t10nc), and a CORRECTION to the account
in that bead. The shape under suspicion is::

    subprocess.run(argv, capture_output=True, timeout=5)

nexus-t10nc's census found 81 sites of it in ``src/nexus`` and exactly one
that did it correctly. The bead states the mechanism as: on
``TimeoutExpired`` CPython kills the direct child and then keeps draining
the pipes until EOF, which never arrives while a grandchild holds the write
end, so ``timeout=`` bounds nothing.

THAT IS TRUE ON WINDOWS AND FALSE ON POSIX, and the difference was measured
here rather than reasoned about. ``subprocess.run`` in CPython 3.12.11
reads::

    except TimeoutExpired as exc:
        process.kill()
        if _mswindows:
            exc.stdout, exc.stderr = process.communicate()   # NO timeout
        else:
            process.wait()                                   # child only
        raise

So the unbounded post-kill drain is inside ``if _mswindows``. On POSIX the
call is ``process.wait()`` on a just-SIGKILLed direct child. ``wait()`` is
itself untimed, so the step that makes it finite is worth stating: the child
is already dying when it is called, and no descendant can delay it — where
the Windows ``communicate()`` waits on the PIPE, which any descendant can
hold open.

That is pinned by
``tests/test_bounded_subprocess.py::test_stock_subprocess_run_does_not_hang_on_posix``,
which runs four grandchild-holding-the-pipe shapes against the STOCK call
and asserts each returns inside its own timeout. It is a test rather than a
sentence here because this claim first shipped as prose in three places at
once, resting on an interactive probe that was recorded nowhere runnable,
and a fix-check pass caught that. It goes red if CPython moves the drain out
from under ``if _mswindows``.

The two platforms therefore have DIFFERENT defects, and this module fixes
both for different reasons:

* WINDOWS — a genuine unbounded hang. The post-kill ``communicate()`` has
  no timeout and blocks until every holder of the pipe's write end exits.
  This is where the one MEASURED instance lives: ``hooks/verification_
  config.py`` ran ``git -C ... rev-parse --git-common-dir`` with a 5.0s
  timeout and was sampled still blocked at 25s (nexus-c1, on qwentescence,
  from a stack dump of the already-bounded hook). That is what
  ``hooks.json`` wires on Stop, which is why a Windows session answers and
  then sits. :func:`run_bounded` reaps with an explicit
  ``timeout=REAP_TIMEOUT_S``, so the drain is bounded on Windows too.

* POSIX — not a hang, a LEAK. ``process.wait()`` reaps the direct child and
  says nothing about its descendants, so every timed-out call can leave
  grandchildren running indefinitely. :func:`run_bounded` group-kills, so
  they do not survive the bound.

THE FINDING THAT STILL DOES NOT FIT, kept because it is the only one that
was actually measured and because smoothing it over is how this area
produced two confident wrong mechanisms in two days. ``rev-parse`` with
stdout piped is leaf-shaped: the pager is suppressed, no hooks run, no
credential helper runs. So a git-spawned grandchild does not explain the
25s block, and on Windows the write end was held by something that is not a
descendant of that git. A labelled HYPOTHESIS — Windows handle inheritance
leaking a pipe write end into a SIBLING process spawned concurrently from
another thread, which the MCP server's hook path does by construction — is
carried in nexus-t10nc and in RDR-218 Gap 4. Nobody has run the two-thread
experiment that would settle it. This module bounds the symptom either way,
which is not the same as having explained it.

WHY A SHARED HELPER RATHER THAN 81 FIXES. The correct pattern already
existed, in exactly one place: ``aspect_extractor._run_claude_isolated``
sets ``start_new_session=True`` and group-kills before reaping. It has been
right since it was written and nothing else reached for it, because there
was nothing to reach for. That is the same shape as ``_locking.py`` being
bypassed by a direct ``fcntl`` import — a correct pattern with no reusable
form gets re-derived or, more often, not.

THE RESIDUAL, inherited from that original and not solved here: a
grandchild that calls ``setsid`` and creates its OWN session is in a
different process group and is not reached by the group kill. Bounding that
needs a process-tree walk or a cgroup, neither of which is justified by any
site this repo has.

WINDOWS (the branch nexus-34f7r builds on; do not widen it without that
bead). Two facts, both of which an ``except OSError`` gets wrong:

* ``os.killpg`` does not EXIST on Windows. It raises ``AttributeError``,
  not ``OSError``/``ProcessLookupError``, so a killpg wrapped in an
  OSError-only handler is a silent no-op there rather than a fallback.
* ``start_new_session=True`` is ACCEPTED AND IGNORED on Windows. There is
  no session, so there is no group to kill.

The branch therefore cannot be "kill the group, fall back to the process".
It is "there is no group; kill the process and say so" — :func:`kill_child_
and_descendants` returns the reach it actually achieved, and the caller
logs it, so a Windows timeout is visibly weaker rather than quietly weaker.

REAL WINDOWS CONTAINMENT (nexus-6y4e0): a Job Object, assigned to the child
right after spawn via :func:`nexus.util.process_group.contain`. Every
descendant the child spawns afterward joins the same job automatically, so
:func:`kill_child_and_descendants` reaching the job (via
:func:`nexus.util.process_group.kill_tree`) reaches the whole tree, not
just the direct child — closing the job's last handle terminates every
process still assigned to it (``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``). No
``taskkill`` spawn, so the "second unbounded call inside a timeout handler"
concern above does not apply: closing a handle is not a subprocess.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Mapping, Sequence
from typing import IO, Any, Literal

import structlog

from nexus.util.nx_argv import argv_off_cwd

_log = structlog.get_logger(__name__)

#: Seconds allowed for the post-kill reap. The group is already SIGKILLed
#: when this starts, so it bounds a drain of pipes nobody is writing to any
#: more; it exists so a pathological case cannot re-hang the handler.
REAP_TIMEOUT_S: float = 5.0

#: What :func:`kill_child_and_descendants` managed to reach. ``"group"`` is
#: the child and every descendant that stayed in its process group;
#: ``"process"`` is the direct child only, which is all Windows can do and
#: all that is left on POSIX when the group is already gone.
KillReach = Literal["group", "process", "none"]


def kill_child_and_descendants(
    proc: subprocess.Popen[Any], job: int | None = None, *, spare_tracker: bool = True,
) -> KillReach:
    """SIGKILL ``proc``'s whole process group, returning the reach achieved.

    This is the single named platform branch for "stop this child and
    everything under it". nexus-34f7r's audit of the process primitives
    builds on this function rather than beside it, so the AttributeError
    fact below has one home.

    *job* is the Windows job-object handle :func:`run_bounded` obtained
    from :func:`nexus.util.process_group.contain` at spawn time (``None``
    on POSIX, or when containment could not be established). When
    present, it is closed instead of killing only the direct child —
    nexus-6y4e0's actual tree reach on Windows, where there is no process
    group to fall back to.

    Returns ``"group"`` when the process group (POSIX) or job object
    (Windows, *job* not ``None``) was signalled/closed, ``"process"`` when
    only the direct child could be killed (Windows with no job — the
    pre-nexus-6y4e0 reach), and ``"none"`` when the child was already gone.

    *spare_tracker* (POSIX) is :func:`nexus.util.process_group.safe_killpg`'s:
    ``False`` only for a child that cannot have a ``multiprocessing`` resource
    tracker in its group.

    CALLER CONTRACT: ``proc`` was spawned with ``start_new_session=True``,
    which is what :func:`run_bounded` does. That makes the child a session
    and group leader, so its pgid EQUALS its pid, and the second lookup
    below relies on it.

    THE macOS DIVERGENCE, measured here and not guessed: ``os.getpgid`` on
    a child that has exited but not been reaped raises
    ``ProcessLookupError`` on macOS where it succeeds on Linux. That is not
    an edge case for this function -- it is the MAIN case. The scenario a
    group kill exists for is "the direct child exited and its grandchildren
    survive holding the pipe", and in that scenario the direct child is
    precisely a zombie. A first draft of this function called ``getpgid``
    and fell back to ``proc.kill()`` on failure, so on macOS it degraded to
    killing only the already-dead child and left the grandchild holding the
    pipe for the whole reap -- the exact defect this module was written to
    remove, reinstated by its own error handler. The differential test is
    what caught it; a test that only asserted ``TimeoutExpired`` would have
    passed on the broken version.
    """
    if getattr(os, "killpg", None) is None:
        # Windows. No process group -- but nexus-6y4e0 (job): if run_bounded
        # obtained a job object at spawn, closing it reaches the whole tree.
        from nexus.util.process_group import kill_tree  # noqa: PLC0415 — deferred: avoids import-time cost on the POSIX-only path above

        if job is not None and kill_tree(proc, job):
            return "group"
        # No job (containment failed or was never attempted), or the job
        # close itself failed (job already gone). Kill the direct child and
        # report the weaker reach honestly.
        try:
            proc.kill()
        except (ProcessLookupError, PermissionError, OSError):
            return "none"
        return "process"

    # nexus-x3m8e: the group kill goes through nexus.util.process_group, the
    # one module that sends a hard group signal, because a SIGKILL of the whole
    # group also kills the group's multiprocessing resource tracker before it
    # can sem_unlink the pool's named semaphores. It spares the tracker.
    from nexus.util.process_group import safe_killpg, safe_killpg_group  # noqa: PLC0415 — deferred: avoids import-time cost on the common path

    # Ask the OS for the group while the child is still alive to be asked.
    if safe_killpg(proc, spare_tracker=spare_tracker):
        return "group"

    # The child is a zombie (macOS) or otherwise unlookupable. Under the
    # caller contract above its pid IS its pgid, and the group can still
    # hold live grandchildren, so signal it directly rather than giving up
    # on the group.
    if safe_killpg_group(proc.pid, spare_tracker=spare_tracker):
        return "group"

    try:
        proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        return "none"
    return "process"


def _isolation_kwargs(base: dict[str, Any], extra_creationflags: int) -> dict[str, Any]:
    """*base* (``isolation_popen_kwargs()``) with *extra_creationflags* merged into its
    ``creationflags`` when it has one (Windows); *base* unchanged otherwise."""
    if extra_creationflags and "creationflags" in base:
        return {**base, "creationflags": base["creationflags"] | extra_creationflags}
    return base


def run_bounded(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    input: str | bytes | None = None,  # noqa: A002 - mirrors subprocess.run's own name
    stdin: IO[Any] | int | None = None,
    text: bool = True,
    encoding: str | None = "utf-8",
    errors: str | None = "replace",
    check: bool = False,
    stdout: IO[Any] | int = subprocess.PIPE,
    stderr: IO[Any] | int = subprocess.PIPE,
    extra_creationflags: int = 0,
    contained: bool = True,
    kill_on_interrupt: bool = False,
    reap_group_on_return: bool = False,
    spare_resource_tracker: bool = True,
) -> subprocess.CompletedProcess[Any]:
    """``subprocess.run(capture_output=True, timeout=...)`` that is actually bounded.

    Drop-in for the capture+timeout shape: same return type, same
    ``TimeoutExpired``/``CalledProcessError`` contract. The difference is
    that on timeout the child's whole process group is killed BEFORE the
    reaping drain, so no surviving grandchild can hold the pipe open past
    ``timeout``.

    ``timeout`` is required and has no default. Every site that reaches for
    this helper is one that already decided how long it was willing to
    wait; a default would let a new site inherit someone else's number.

    ``stdout`` and ``stderr`` default to ``PIPE``, which is the capture
    shape this exists for. They are overridable — with ``DEVNULL``, or with
    an open file — because the reason to reach for this helper is the group
    kill, not the capture: a site that redirects to a file still leaks the
    descendants of a timed-out child, and that is the POSIX half of the
    defect. ``nexus-t10nc`` drained one such site
    (``commands/doctor.py``'s MinerU parse probe, which redirects
    PRECISELY because a pipe deadlocked against the pool it spawns).

    *extra_creationflags* (Windows only, ignored elsewhere) is OR-ed into the
    ``CREATE_NEW_PROCESS_GROUP`` this helper always sets: the way a caller asks for
    ``DETACHED_PROCESS`` and the like without giving up the group kill
    (RDR-224, nexus-f9bgu.33: the console helper must start with no console).

    *contained* (Windows only; POSIX has no job to skip) is ``True`` by default:
    the child joins a fresh KILL_ON_JOB_CLOSE job object, which this function closes
    on EVERY return, killing whatever the child left running. A caller whose child
    starts something meant to outlive the call (the setup tools start ``nx_setup.py``,
    which detaches a build, nexus-sv2wx.16; ``nx daemon service start`` and ``nx mineru
    start``, which detach a supervisor and a server, nexus-9pc2f) passes ``False``: no job is created, so
    nothing is killed on return and the child may break away from the caller's own
    job. A timeout then reaches the direct child only, the same reach as a failed
    containment.

    *kill_on_interrupt* (default False) extends the group kill to any exception that
    interrupts the wait (``KeyboardInterrupt``, or one a signal handler raises). The
    child runs in its own session, so a Ctrl-C at the terminal never reaches it, and
    without this flag it keeps running after the caller has unwound. A caller that
    undoes work after an interrupt (``nx daemon service pg-upgrade``'s rollback) must
    not do so while the child can still write: it passes True, and the child's group
    is killed and reaped BEFORE the exception continues (nexus-j738q).

    *encoding* and *errors* decode the child's pipes (and encode ``input=``)
    in text mode; they are ignored when ``text=False``. The default is UTF-8,
    not the locale's encoding, which is cp1252 on an English Windows install
    (nexus-ikoqj): the children of every caller (git, bd, uv, nx, gh, pg_ctl,
    psql, ps, launchctl, systemctl, osascript, the formatters) write UTF-8. A
    caller whose child is a native Windows tool (``schtasks``) passes the
    console code page explicitly, as ``installer._run_manager`` does. *errors*
    defaults to ``"replace"``: a byte that is not UTF-8 (a Python child's
    traceback written in cp1252 before ``nexus.cli`` reconfigures its streams)
    comes back as U+FFFD rather than raising ``UnicodeDecodeError`` out of a
    call whose callers catch ``OSError`` and ``TimeoutExpired``. Pass
    ``errors="strict"`` where a malformed byte must fail.

    *reap_group_on_return* (default False) also kills the child's group when the child exits on its
    own. Windows' default containment already does that on every return; POSIX does it only on a
    timeout, so a grandchild the child left behind (MinerU's render-executor pool after a doctor
    real-parse probe, labrun-pex) outlives the call. A caller whose child must not leave anything
    running passes True. Never pass it for a child that starts a daemon on purpose. It only acts when
    the call returns on its own: a grandchild holding the default ``PIPE`` stdout keeps
    ``communicate()`` waiting until the timeout path, so redirect to a file or ``DEVNULL`` (the
    doctor probe does). On Windows with ``contained=False`` there is no job and it does nothing.

    *spare_resource_tracker* (default True) keeps a ``multiprocessing`` resource tracker in the
    child's group alive through a hard kill, which takes a read of the process table: seconds on a
    loaded macOS box (2.6 s measured for one ``ps``), after ``timeout`` has already run out. A caller
    with a deadline whose child is not a Python program using ``multiprocessing`` (git, gh, bd) passes
    False and the group is killed at once (nexus-od6ju.2). Nothing changes on Windows.

    Raises ``subprocess.TimeoutExpired`` on timeout, after the kill and the
    reap, so callers that already handle it keep working unchanged.
    """
    if input is not None and stdin is not None:
        raise ValueError("run_bounded: pass input= or stdin=, not both")

    # RDR-224 critique S1 (nexus-f9bgu.37): on Windows ``CreateProcess`` searches the
    # parent's current directory before ``PATH``, and nx commands run in a cloned
    # repository, so a bare ``git`` / ``bd`` head would run a planted ``git.exe``.
    # Resolved here, once, for every caller. POSIX and an absolute head are
    # unchanged; a tool found only in the cwd raises the ``FileNotFoundError`` that
    # a missing tool raised from ``Popen``, inside the caller's own handler.
    if not isinstance(argv, (str, bytes)):
        argv = argv_off_cwd(argv)

    from nexus.util.process_group import contain, isolation_popen_kwargs, release  # noqa: PLC0415 — deferred: avoids import-time cost on the hot common path

    proc = subprocess.Popen(  # noqa: S603 - argv is a sequence, never a shell string
        argv,
        stdin=subprocess.PIPE if input is not None else stdin,
        stdout=stdout,
        stderr=stderr,
        text=text,
        # Only in text mode: Popen turns ``encoding`` or ``errors`` alone into
        # text mode, which would hand a ``text=False`` caller str, not bytes.
        encoding=encoding if text else None,
        errors=errors if text else None,
        cwd=cwd,
        env=env,
        # POSIX: start_new_session=True -- makes the child a session/group
        # leader so the whole group is killable as a unit. Windows:
        # creationflags=CREATE_NEW_PROCESS_GROUP -- see the module
        # docstring; kill_child_and_descendants owns the platform split.
        **_isolation_kwargs(isolation_popen_kwargs(), extra_creationflags),
    )
    # nexus-6y4e0: assign to a Windows job object right away, so every
    # descendant this child spawns from here on joins it automatically. A
    # no-op returning None on POSIX (the process group above already
    # contains the tree) or on any Windows failure (degrades to the
    # single-process reach kill_child_and_descendants already reported).
    job = contain(proc) if contained else None
    try:
        try:
            out, err = proc.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired:
            reach = kill_child_and_descendants(proc, job, spare_tracker=spare_resource_tracker)
            # Already closed (or its close was already attempted) by the
            # call above -- the finally below must never touch it again.
            job = None
            with contextlib.suppress(Exception):
                proc.communicate(timeout=REAP_TIMEOUT_S)
            _log.warning(
                "bounded_subprocess_timeout",
                argv0=argv[0] if argv else None,
                timeout_s=timeout,
                kill_reach=reach,
                # "process" means descendants of this child, if any, survived
                # the bound. On Windows that is every time; on POSIX it means
                # the group was already gone.
                descendants_reached=(reach == "group"),
            )
            raise
        except BaseException:
            if not kill_on_interrupt:
                raise
            # An interrupt (Ctrl-C, or a signal handler's exception): kill the group, then reap
            # it, so the caller never unwinds while the child can still run.
            kill_child_and_descendants(proc, job)
            job = None
            with contextlib.suppress(Exception):
                proc.communicate(timeout=REAP_TIMEOUT_S)
            raise
        if reap_group_on_return:
            # The child exited on its own; kill what it left in its group (POSIX) or job (Windows). The
            # leader is reaped by now, so POSIX goes by the recorded pgid (safe_killpg_group). The call
            # it was asked to bound has succeeded: a failure here is logged, never raised into it.
            try:
                kill_child_and_descendants(proc, job)
            except Exception as exc:  # noqa: BLE001 — a reap failure must not turn a finished call into an error
                _log.warning("bounded_subprocess_reap_on_return_failed", argv0=argv[0] if argv else None,
                             error=f"{type(exc).__name__}: {exc}")
            job = None
    finally:
        # nexus-6y4e0 review (CRITICAL): contain()'s handle must close on
        # EVERY outcome, not only the except branch above -- success and a
        # non-zero return (via ``check=True``'s CalledProcessError, raised
        # below, AFTER this finally already ran) never touched it and
        # leaked it every time. A no-op when job is already None: POSIX
        # (contain() never assigned one) or the timeout path above (which
        # already released it and cleared its own local `job`).
        release(job)

    completed = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    if check:
        completed.check_returncode()
    return completed
