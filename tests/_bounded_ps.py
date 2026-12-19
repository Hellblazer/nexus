# SPDX-License-Identifier: AGPL-3.0-or-later
"""A probe command that answers within a fixed time once it is spawned (nexus-zzbtl).

``subprocess.run(..., timeout=T)`` is not a bound: on a timeout it kills the child and then calls an
unbounded ``wait()``. A child stuck inside the kernel (state ``U`` on macOS, where the process table
walk itself blocked) cannot exit, so the wait runs as long as the kernel does. Measured 2026-12-17:
the process listing under ``run(timeout=10)`` held the session-autouse reaper in
``tests/conftest.py`` for 593 s, and the push gate's 600 s check limit killed the whole run.

:func:`bounded_run` reads the child's stdout on a daemon thread and waits on an event, never on the
child. On a timeout the child gets one ``kill()`` and is abandoned: nothing waits on it without a
limit, and the OS collects it when it can (a later call reaps abandoned children that have exited).
Output is capped at ``MAX_OUTPUT_BYTES`` and decoded with ``errors="replace"``, so a chatty or
non-UTF-8 child cannot grow memory or raise. A probe is a hint, never a verdict: every give-up
returns ``None`` and each caller keeps its own "unknown" value.

KNOWN GAP: the spawn itself (fork or posix_spawn inside ``Popen``) is not bounded. The measured
stall was a ``ps`` that had started and could not finish, not a spawn that never returned.

A give-up is also recorded in :data:`NOTICES`, which ``tests/conftest.py`` prints from
``pytest_terminal_summary`` (a structlog warning during session setup is captured and never shows on
a passing run), and which an xdist worker hands to its controller through ``workeroutput``.

Callers: ``tests/conftest.py`` (the process listing and the service-manager reads),
``tests/_xdist_cap.py`` (``sysctl``, ``ipcs``) and ``tests/_tmp_root.py`` (the exec probe). Not moved:
``tests/_engine_substrate.py`` ``_psql_command``, because the engine-substrate tests stub its
``subprocess.run`` as their seam; ``tests/_pg_ctl.py`` ``pg_ctl_start``, because ``pg_ctl start -w`` leaves a postmaster holding its stdout and
stderr, so its output goes to files (a pipe reader would never see EOF) and its callers rely on
``CalledProcessError`` and ``TimeoutExpired``.
"""
from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Mapping, Sequence

import structlog

_log = structlog.get_logger(__name__)

#: ps gets longer than the other probes: a slow ps that finishes under load is better than skipping
#: the stale-daemon reap. Read at call time so a test can shorten it.
PS_TIMEOUT_S: float = 30.0

#: Most bytes of a child's stdout that are kept. Read at call time so a test can lower it.
MAX_OUTPUT_BYTES: int = 4 * 1024 * 1024

_PS_ARGV: tuple[str, ...] = ("ps", "-ww", "-eo", "pid=,command=")

#: One line per give-up or truncation in this process, in order, for the terminal summary.
NOTICES: list[str] = []

#: Children killed after a timeout that may still be stuck in the kernel. Holding the reference keeps
#: ``Popen.__del__`` from warning about a running child; each call prunes the ones that have exited.
_ABANDONED: list[subprocess.Popen[bytes]] = []


def add_notice(line: str) -> None:
    """Record *line* for the terminal summary."""
    NOTICES.append(line)


def write_notices(terminalreporter) -> None:
    """Print each distinct notice once, with a count when several workers raised it."""
    seen: dict[str, int] = {}
    for line in NOTICES:
        seen[line] = seen.get(line, 0) + 1
    for line, count in seen.items():
        terminalreporter.write_line(f"nexus test probe: {line}" + (f" (x{count})" if count > 1 else ""))


def publish_worker_notices(config) -> None:
    """An xdist worker hands its notices to the controller through ``workeroutput``; a controller or serial run prints its own."""
    if (worker_output := getattr(config, "workeroutput", None)) is not None:
        worker_output["probe_notices"] = list(NOTICES)


def collect_worker_notices(node) -> None:
    """Controller side: take the notices a finished xdist worker published."""
    for line in (getattr(node, "workeroutput", None) or {}).get("probe_notices", []):
        add_notice(line)


def _prune_abandoned() -> None:
    _ABANDONED[:] = [p for p in _ABANDONED if p.poll() is None]


def parse_ps(out: str) -> list[tuple[int, str]]:
    """(pid, cmdline) rows from ``ps -eo pid=,command=`` output; lines without a numeric pid are skipped."""
    rows: list[tuple[int, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        pid_s, _, cmd = line.partition(" ")
        if not pid_s.isdigit():
            continue
        rows.append((int(pid_s), cmd))
    return rows


def _give_up(proc: subprocess.Popen[bytes], command: str, limit: float) -> None:
    _log.warning("probe_gave_up", command=command, timeout_s=limit, pid=proc.pid, action="killed, not waited on")
    add_notice(f"gave up on `{command}` after {limit:g}s (child killed, not waited on); this probe's result is unknown")
    try:
        proc.kill()
    except OSError:
        pass
    # The stdout pipe is left to the reader thread: closing a BufferedReader another thread is
    # blocked reading would itself block.
    _ABANDONED.append(proc)


def bounded_run(
    argv: Sequence[str],
    *,
    timeout: float,
    env: Mapping[str, str] | None = None,
    raise_spawn_errors: bool = False,
    merge_stderr: bool = False,
) -> tuple[int, str] | None:
    """``(returncode, stdout)`` of *argv*, or ``None`` when it did not finish in *timeout* seconds or
    could not be spawned.

    Never raises for a child's behaviour and never waits on a child it has given up on. Output beyond
    ``MAX_OUTPUT_BYTES`` is dropped and the child killed (the return code is then the kill's).

    A spawn failure (EACCES on a noexec mount, EAGAIN on a full process table) is not a timeout. It is
    logged and noted for the terminal summary either way; a caller whose answer IS "can this run?" passes
    ``raise_spawn_errors=True`` to get the ``OSError`` instead of ``None``. ``merge_stderr`` returns the
    child's stderr in the same text, for a caller that reports why a command failed.
    """
    command = " ".join(argv)
    _prune_abandoned()
    cap = MAX_OUTPUT_BYTES
    try:
        proc = subprocess.Popen(  # noqa: S603 -- caller-fixed argv
            list(argv), stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
            env=None if env is None else dict(env),
        )
    except (OSError, ValueError) as exc:
        _log.warning("probe_failed", command=command, error=repr(exc))
        add_notice(f"could not start `{command}`: {exc!r}; this probe's result is unknown")
        if raise_spawn_errors:
            raise
        return None
    buf = bytearray()
    done = threading.Event()

    def _read() -> None:
        try:
            stream = proc.stdout
            while stream is not None:
                chunk = stream.read1(65536)
                if not chunk:
                    break
                buf.extend(chunk[: cap - len(buf)])
                if len(buf) >= cap:
                    break
        except (OSError, ValueError):
            pass
        finally:
            done.set()

    deadline = time.monotonic() + timeout
    try:
        threading.Thread(target=_read, name="bounded-run-reader", daemon=True).start()
    except RuntimeError as exc:  # "can't start new thread": do not leak the child, and say it is a spawn failure
        _log.warning("probe_failed", command=command, error=repr(exc))
        add_notice(f"could not start a reader for `{command}`: {exc!r}; this probe's result is unknown")
        try:
            proc.kill()
        except OSError:
            pass
        _ABANDONED.append(proc)
        if raise_spawn_errors:
            raise OSError(f"could not start a reader for {command}: {exc}") from exc
        return None
    if not done.wait(timeout):
        _give_up(proc, command, timeout)
        return None
    truncated = len(buf) >= cap
    try:
        if truncated:
            try:
                proc.kill()
            except OSError:
                pass  # it exited on its own between the read and the kill
            returncode = proc.wait(timeout=2.0)
        else:
            returncode = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        _give_up(proc, command, timeout)
        return None
    if truncated:
        _log.warning("probe_truncated", command=command, cap_bytes=cap)
        add_notice(f"`{command}` printed over {cap} bytes; the output was cut and the child killed")
    return returncode, bytes(buf).decode("utf-8", errors="replace")


def bounded_ps_all(timeout: float | None = None) -> list[tuple[int, str]]:
    """(pid, cmdline) for every live process, or ``[]`` when the listing did not answer in time."""
    result = bounded_run(_PS_ARGV, timeout=PS_TIMEOUT_S if timeout is None else timeout)
    return [] if result is None else parse_ps(result[1])
