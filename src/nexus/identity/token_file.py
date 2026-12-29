# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The per-process token file (RDR-253 "Handover to the MCP server").

``<config>/identity/<claude pid>.<startedAt>.token``, mode 0600, one file per process start: two processes that
resume one session id never share one, and a superseded process's children never read the new holder's token.
The hook writes it after a bind; the MCP server reads it at start, re-reads it on every heartbeat, and rewrites it
when it refreshes the token (under 50 minutes of life left); every ``nx`` in a Bash child of the session reads the nearest Claude
ancestor's. It holds the identity and generation as well as the token, so the resolver can compare the file with
the session index (a Bash child started before a cross-seat ``/resume``) and a Step 1 engine, which sends no token,
still leaves the file that says who the process is.

A delegated child's file is named by ``NX_IDENTITY_TOKEN`` and has the same shape.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexus.daemon.replace_guard import replace_with_retry

IDENTITY_DIR_NAME = "identity"
_TOKEN_NAME = re.compile(r"^(?P<pid>[0-9]+)\.(?P<started_at>[0-9]+)\.token$")
_LOCK_NAME = re.compile(r"^(?P<pid>[0-9]+)\.(?P<started_at>[0-9]+)\.token(\.bind)?\.lock$")

#: How long a binder waits for the creation lock (:func:`creating_locked`) before it gives up. Its holder is another
#: binder of the same Claude process making the same identity, a few round trips; a longer wait is a stuck holder, and the
#: SessionStart hook has 40 s for everything it does (hooks.json).
CREATE_LOCK_WAIT_S: float = 5.0
CREATE_LOCK_POLL_S: float = 0.05


class CreateLockBusy(Exception):
    """Another binder of this process still held the creation lock at the deadline."""


@dataclass(frozen=True)
class TokenFile:
    """What the file holds. ``token`` and ``expires_at`` (Unix seconds) are None against an engine that issues no
    identity tokens; ``proc_start`` is the process's OS start time, which the hook's cleanup compares."""

    identity: str
    generation: int
    token: str | None = field(repr=False)
    expires_at: float | None
    session_id: str | None
    pid: int
    started_at: int
    proc_start: str | None
    host: str | None = None
    written_at: float = 0.0
    #: The Claude registry directory (``<claude config>/sessions``) this process's registry file lives in. A holder
    #: check reads one registry directory only; a holder recorded under another one is not this reader's to judge.
    registry_dir: str | None = None
    #: Every session id this process has had under the identity named above (``/clear``, ``/branch`` and resume add
    #: one; a cross-seat switch starts the list again). A Bash child whose ``CLAUDE_CODE_SESSION_ID`` is in the list
    #: needs no engine lookup to be known to belong to the identity.
    session_ids: tuple[str, ...] = ()
    #: The session of a ``/resume`` whose bind kept this identity instead of the resumed one, so that a hook waiting to
    #: see its session here stops waiting. The next bind that writes the file drops it.
    declined_session_id: str | None = None


def identity_dir(config_dir: Path) -> Path:
    return Path(config_dir) / IDENTITY_DIR_NAME


def token_path(directory: Path, pid: int, started_at: int) -> Path:
    return Path(directory) / f"{pid}.{started_at}.token"


def parse_token_name(path: Path) -> tuple[int, int] | None:
    """``(pid, startedAt)`` from a token file's name, or None for any other name."""
    m = _TOKEN_NAME.match(Path(path).name)
    return (int(m["pid"]), int(m["started_at"])) if m else None


def parse_lock_name(path: Path) -> tuple[int, Path] | None:
    """``(pid, token file)`` from the name of a token file's write or creation lock, or None for any other name."""
    path = Path(path)
    m = _LOCK_NAME.match(path.name)
    return (int(m["pid"]), path.with_name(f"{m['pid']}.{m['started_at']}.token")) if m else None


def _publish(path: Path, record: TokenFile) -> None:
    from nexus._winsec import make_user_dir, open_private  # noqa: PLC0415 — deferred: hook import cost

    make_user_dir(path.parent)
    stamped = TokenFile(**{**asdict(record), "written_at": record.written_at or time.time()})
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        fd = open_private(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)  # owner-only before a byte is written, on Windows too
        try:
            os.write(fd, json.dumps(asdict(stamped)).encode("utf-8"))
        finally:
            os.close(fd)
        replace_with_retry(str(tmp), str(path), raise_original=True)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def write_token_file(path: Path, record: TokenFile) -> None:
    """Publish *record* at *path*: a temp file created 0600 (so no moment has wider permissions), then one atomic
    rename, so a concurrent reader never sees a torn file. A failed write removes its temp file."""
    _publish(Path(path), record)


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold the file lock of the token file at *path* (``<name>.lock``, advisory, every writer here takes it): a
    read-modify-write of the file is then one step, so the hook's rewrite and the server's cannot interleave."""
    from nexus._locking import lock_fd, unlock_fd  # noqa: PLC0415 — deferred: hook import cost
    from nexus._winsec import make_user_dir, open_private  # noqa: PLC0415

    make_user_dir(Path(path).parent)
    fd = open_private(Path(path).with_name(Path(path).name + ".lock"), os.O_CREAT | os.O_WRONLY)
    try:
        lock_fd(fd, blocking=True)
        yield
    finally:
        try:
            unlock_fd(fd)
        finally:
            os.close(fd)


def update_token_file(path: Path, mutate: Callable[[TokenFile | None], TokenFile | None]) -> TokenFile | None:
    """Compare-and-swap: under the file lock, read the current record, let *mutate* return the record to write (or
    None to leave the file as it is, for a caller that finds it names another identity or generation than the one it
    meant to update). Returns what the file holds afterwards."""
    path = Path(path)
    with locked(path):
        current = read_token_file(path)
        updated = mutate(current)
        if updated is None:
            return current
        _publish(path, updated)
        return updated


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def read_token_file(path: Path) -> TokenFile | None:
    """The file at *path*, or None when it is absent, unreadable or not a token file. Never raises."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    identity, generation = data.get("identity"), _opt_int(data.get("generation"))
    pid, started_at = _opt_int(data.get("pid")), _opt_int(data.get("started_at"))
    if not isinstance(identity, str) or not identity or generation is None or pid is None or started_at is None:
        return None
    return TokenFile(
        identity=identity, generation=generation, token=_opt_str(data.get("token")),
        expires_at=_opt_num(data.get("expires_at")), session_id=_opt_str(data.get("session_id")), pid=pid,
        started_at=started_at, proc_start=_opt_str(data.get("proc_start")), host=_opt_str(data.get("host")),
        written_at=_opt_num(data.get("written_at")) or 0.0, registry_dir=_opt_str(data.get("registry_dir")),
        session_ids=tuple(x for x in (data.get("session_ids") or ()) if isinstance(x, str) and x)
        if isinstance(data.get("session_ids"), list) else (),
        declined_session_id=_opt_str(data.get("declined_session_id")),
    )


@contextlib.contextmanager
def creating_locked(path: Path, *, wait_s: float | None = None) -> Iterator[None]:
    """Hold the lock under which an identity is created for the token file at *path*: a lock of its own
    (``<name>.bind.lock``), since the writes made while it is held take the file's. It is held across an engine call, so
    it is never waited on without limit: after *wait_s* (:data:`CREATE_LOCK_WAIT_S`) it raises :class:`CreateLockBusy`."""
    from nexus._locking import lock_fd, unlock_fd  # noqa: PLC0415 — deferred: hook import cost
    from nexus._winsec import make_user_dir, open_private  # noqa: PLC0415

    path = Path(path)
    make_user_dir(path.parent)
    fd = open_private(path.with_name(path.name + ".bind.lock"), os.O_CREAT | os.O_WRONLY)
    try:
        deadline = time.monotonic() + (CREATE_LOCK_WAIT_S if wait_s is None else wait_s)
        while True:
            try:
                lock_fd(fd, blocking=False)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise CreateLockBusy(path.name) from None
                time.sleep(CREATE_LOCK_POLL_S)
        try:
            yield
        finally:
            unlock_fd(fd)
    finally:
        os.close(fd)


def delete_token_file(path: Path) -> None:
    """Best-effort, idempotent delete, of the file and its locks: for a file whose process is done with it."""
    for victim in (Path(path), Path(path).with_name(Path(path).name + ".lock"),
                   Path(path).with_name(Path(path).name + ".bind.lock")):
        with contextlib.suppress(OSError):
            victim.unlink()


def delete_files_naming(directory: Path, pid: int, identity: str) -> None:
    """Delete the token files of process *pid* that name *identity*, which the engine has no record of. Each is read and
    deleted under its write lock, so a file a hook has just rewritten for another identity is left. The lock files stay:
    the process runs, a writer may hold or be waiting on one, and a new file under the same name would be a second lock
    beside it. The sweep removes them once the process is gone. Best effort."""
    for path in token_files(directory):
        if parse_token_name(path)[0] != pid:
            continue
        with contextlib.suppress(OSError):
            with locked(path):
                record = read_token_file(path)
                if record is None or record.identity != identity:
                    continue
                path.unlink()


def token_files(directory: Path) -> list[Path]:
    """Every per-process token file in *directory* (the delegated ones live in a subdirectory and are not listed)."""
    try:
        return sorted(p for p in Path(directory).iterdir() if parse_token_name(p) is not None)
    except OSError:
        return []


def ancestor_token_path(directory: Path, claude_pid: int, sessions_dir: Path | None = None) -> Path | None:
    """The token file path of the Claude process *claude_pid*: its pid and the ``startedAt`` its registry file
    records. None when the process has no readable registry file (the file's name cannot be known)."""
    from nexus.identity.holder import read_registry_entry  # noqa: PLC0415 — holder imports nothing from here; deferred for symmetry with the hook's cost budget

    entry = read_registry_entry(claude_pid, sessions_dir)
    if entry is None or entry.started_at is None:
        return None
    return token_path(directory, claude_pid, entry.started_at)
