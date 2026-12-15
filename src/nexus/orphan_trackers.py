# SPDX-License-Identifier: AGPL-3.0-or-later
"""The orphan multiprocessing tracker census behind ``nx doctor --check-resources`` (bead nexus-9h1s).

Each orphan tracker (``ppid`` 1, a ``multiprocessing`` resource tracker or spawn child) holds POSIX semaphores until it
is reaped; the namespace is bounded (``kern.posix.sem.max=10000`` on macOS), so a high count predicts imminent SemLock
failure even when the live probe still passes. Any orphan is a leak, however few (8.8.0 shakedown: the row printed a
green check below 100, so two six-day-old orphans read as healthy). This module only reads and words; it never signals
a process, and the reap commands it prints are for the person to run.
"""
from __future__ import annotations

#: How many orphan pids the row names before saying "+N more".
PIDS_SHOWN = 10

#: From this many orphans the row is urgent (and goes to stderr).
URGENT_AT = 1000

REAP_HINT = (
    "    Reap inline: python -c 'from nexus.session import "
    "sweep_orphan_resource_trackers; "
    "print(sweep_orphan_resource_trackers())'\n"
    "    Or: ps -eo pid,ppid,command | "
    "awk '$2==1 && /multiprocessing/ {print $1}' | "
    "xargs kill -TERM"
)


def orphan_tracker_pids(*, platform: str | None = None) -> list[int] | None:
    """The PIDs of the PPID=1 multiprocessing tracker orphans visible to this user, in ``ps`` order, or ``None`` if
    they cannot be obtained. Pure read; no side effects.

    ``None`` on Windows (RDR-224, nexus-f9bgu.21): there is no POSIX semaphore namespace for an orphan to leak from
    and no reparenting to pid 1, so the list has no meaning and no ``ps`` is run.
    """
    import sys as _sys  # noqa: PLC0415 — deferred to keep CLI startup fast

    if (platform if platform is not None else _sys.platform) == "win32":
        return None
    try:
        import subprocess  # noqa: PLC0415 — deferred to keep CLI startup fast

        from nexus.session import _parse_orphan_tracker_candidates  # noqa: PLC0415 — deferred local import — avoids import-time cost / circular deps
        from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415 — deferred with subprocess, for the same reason

        ps_output = subprocess.check_output(
            argv_off_cwd(["ps", "-ww", "-eo", "pid,ppid,etime,command"]),
            text=True,
            encoding="utf-8",  # POSIX-only branch (win32 returned above); ps writes the locale's UTF-8
            stderr=subprocess.DEVNULL,
        )
        return _parse_orphan_tracker_candidates(ps_output)
    except Exception:  # noqa: BLE001 — best-effort helper; returns None on any failure
        return None


def pid_list(pids: list[int]) -> str:
    """``pids 1, 2, ... (+N more)``: the first :data:`PIDS_SHOWN` pids, then how many were left out."""
    shown = ", ".join(str(p) for p in pids[:PIDS_SHOWN])
    more = len(pids) - PIDS_SHOWN
    return f"pids {shown}" + (f" (+{more} more)" if more > 0 else "")


def row_lines(pids: list[int]) -> list[tuple[str, bool]]:
    """The doctor's lines for the orphan row as ``(text, to_stderr)``: green for none, a warning that names the pids
    and the reap command for any, urgent (stderr) from :data:`URGENT_AT`."""
    count = len(pids)
    if count >= URGENT_AT:
        return [
            (
                f"[!] orphan multiprocessing trackers: {count} "
                f"(URGENT - reap soon to avoid Errno 28; each leaks "
                f"POSIX semaphores until killed; {pid_list(pids)})",
                True,
            ),
            (REAP_HINT, True),
        ]
    if count > 0:
        advice = "accumulating" if count >= 100 else "leaked, still holding semaphores"
        return [
            (f"[!] orphan multiprocessing trackers: {count} ({advice}; {pid_list(pids)})", False),
            (REAP_HINT, False),
        ]
    return [(f"[✓] orphan multiprocessing trackers: {count}", False)]
