# SPDX-License-Identifier: AGPL-3.0-or-later
"""The orphan multiprocessing tracker census behind ``nx doctor --check-resources`` (bead nexus-9h1s).

Each orphan tracker (``ppid`` 1, a ``multiprocessing`` resource tracker or spawn child) holds POSIX semaphores until it
is reaped; the namespace is bounded (``kern.posix.sem.max=10000`` on macOS), so a high count predicts imminent SemLock
failure even when the live probe still passes. Any orphan is a leak, however few (8.8.0 shakedown: the row printed a
green check below 100, so two six-day-old orphans read as healthy).

The census covers the caller's own processes only: another user's tracker is not this person's to stop, and a doctor
row must not print a command that would signal it. This module only reads and words; it never signals a process.
The one command it prints is a ``kill -TERM`` naming the caller's own listed pids, for the person to run.
"""
from __future__ import annotations

#: How many orphan pids the row names before saying "+N more".
PIDS_SHOWN = 10

#: From this many orphans the row is urgent (and goes to stderr).
URGENT_AT = 1000


def own_orphan_pids(ps_output: str, uid: int) -> list[int]:
    """The orphan tracker pids owned by *uid* in the output of ``ps -ww -eo pid,ppid,uid,etime,command``.

    A row whose uid column is not *uid* is dropped before the orphan test, so another user's tracker is never
    counted or named. Rows that do not parse are skipped, as in the parser this wraps."""
    from nexus.session import _parse_orphan_tracker_candidates  # noqa: PLC0415 — deferred local import — avoids import-time cost / circular deps

    own: list[str] = []
    for line in ps_output.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        if parts[2] != str(uid):
            continue
        own.append(" ".join((parts[0], parts[1], parts[3], parts[4])))
    return _parse_orphan_tracker_candidates("\n".join(own))


def orphan_tracker_pids(*, platform: str | None = None) -> list[int] | None:
    """The PIDs of the caller's own PPID=1 multiprocessing tracker orphans, in ``ps`` order, or ``None`` if they
    cannot be obtained. Pure read; no side effects.

    ``None`` on Windows (RDR-224, nexus-f9bgu.21): there is no POSIX semaphore namespace for an orphan to leak from
    and no reparenting to pid 1, so the list has no meaning and no ``ps`` is run.
    """
    import sys as _sys  # noqa: PLC0415 — deferred to keep CLI startup fast

    if (platform if platform is not None else _sys.platform) == "win32":
        return None
    try:
        import subprocess  # noqa: PLC0415 — deferred to keep CLI startup fast

        from nexus.daemon.service_registry import service_identity  # noqa: PLC0415 — deferred; the one place that reads the uid
        from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415 — deferred with subprocess, for the same reason

        ps_output = subprocess.check_output(
            argv_off_cwd(["ps", "-ww", "-eo", "pid,ppid,uid,etime,command"]),
            text=True,
            encoding="utf-8",  # POSIX-only branch (win32 returned above); ps writes the locale's UTF-8
            stderr=subprocess.DEVNULL,
        )
        return own_orphan_pids(ps_output, int(service_identity()))
    except Exception:  # noqa: BLE001 — best-effort helper; returns None on any failure
        return None


def owner_name() -> str:
    """The caller's login name for the row, or ``you`` when it cannot be read."""
    try:
        import pwd  # noqa: PLC0415 — POSIX only, deferred

        from nexus.daemon.service_registry import service_identity  # noqa: PLC0415 — deferred; the one place that reads the uid

        return pwd.getpwuid(int(service_identity())).pw_name
    except Exception:  # noqa: BLE001 — a name is decoration
        return "you"


def pid_list(pids: list[int]) -> str:
    """``pids 1, 2, ... (+N more)``: the first :data:`PIDS_SHOWN` pids, then how many were left out."""
    shown = ", ".join(str(p) for p in pids[:PIDS_SHOWN])
    more = len(pids) - PIDS_SHOWN
    return f"pids {shown}" + (f" (+{more} more)" if more > 0 else "")


def kill_command(pids: list[int]) -> str:
    """A copy-ready ``kill -TERM`` for the listed pids only (the first :data:`PIDS_SHOWN`), the caller's own.

    A resource tracker ignores SIGTERM by design and exits once the workers holding its pipe are gone, so the
    command is for the workers; a tracker left after that is listed again by the next run and is never SIGKILLed
    (killing one leaks the semaphores it would unlink)."""
    return "kill -TERM " + " ".join(str(p) for p in pids[:PIDS_SHOWN])


def row_lines(pids: list[int]) -> list[tuple[str, bool]]:
    """The doctor's lines for the orphan row as ``(text, to_stderr)``: green for none, a warning that names the
    owner, the pids and a ``kill -TERM`` for them for any, urgent (stderr) from :data:`URGENT_AT`."""
    count = len(pids)
    if count == 0:
        return [(f"[✓] orphan multiprocessing trackers: {count}", False)]
    owner = owner_name()
    hint = (
        f"    Stop them (your processes, owner {owner}): {kill_command(pids)}\n"
        "    A tracker exits once its workers are gone; run `nx doctor --check-resources` again after, and never SIGKILL one."
        + ("\n    More are listed than shown: run the command again for the rest." if count > PIDS_SHOWN else "")
    )
    if count >= URGENT_AT:
        head = (
            f"[!] orphan multiprocessing trackers: {count} "
            f"(URGENT - reap soon to avoid Errno 28; each leaks "
            f"POSIX semaphores until killed; owner {owner}; {pid_list(pids)})"
        )
        return [(head, True), (hint, True)]
    advice = "accumulating" if count >= 100 else "leaked, still holding semaphores"
    return [
        (f"[!] orphan multiprocessing trackers: {count} ({advice}; owner {owner}; {pid_list(pids)})", False),
        (hint, False),
    ]
