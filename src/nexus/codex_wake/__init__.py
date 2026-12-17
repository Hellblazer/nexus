# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opt-in, foreground Desktop wake signal. No mailbox credentials cross processes.

The watcher can see only a census. The Desktop thread's existing UserPromptSubmit
hook does the authenticated, generation-fenced mailbox_peek in its own MCP server.
A successful queue submission is not a receipt. Never retry ambiguous submissions.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from nexus import codex_doctor
from nexus.codex_wake import context as codex_wake_context
from nexus._locking import lock_fd, unlock_fd
from nexus._winsec import make_user_dir, open_private
from nexus.bounded_subprocess import run_bounded
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.db.t2.records import SubspaceCensus
from nexus.identity.bind_client import IdentityClient
from nexus.identity.holder import os_start_time, this_host
from nexus.identity.thread_session import thread_session_id
from nexus.util.nx_argv import which_off_cwd

POLL_SECONDS: int = 5
COOLDOWN_SECONDS: int = 30
REQUEST_SECONDS: float = 3.0


class WakeError(RuntimeError):
    """A failed precondition or loss of the original binding. Messages are safe for display."""


@dataclass(frozen=True)
class Owner:
    thread: str
    identity: str
    generation: int
    pid: int
    proc_start: str
    started_at: int


def verify_owner(thread: str, identity: str, row: dict[str, Any], host: str,
                 start: Callable[[int], str | None]) -> Owner:
    """Match the actual current holder, not a historical session index entry."""
    holder = row.get("holder")
    if not isinstance(holder, dict):
        raise WakeError("No current mailbox holder. Check tuple_subscriptions in the receiving thread.")
    generation, pid, started = row.get("generation"), holder.get("pid"), holder.get("started_at")
    proc_start = holder.get("proc_start")
    if (row.get("id") != identity or row.get("state") != "live" or row.get("liveness") != "live"
            or holder.get("session_id") != thread_session_id(thread) or holder.get("host") != host
            or not all(type(value) is int and value > 0 for value in (generation, pid, started))
            or not isinstance(proc_start, str) or not proc_start or start(pid) != proc_start):
        raise WakeError("The live local binding does not match the requested thread and mailbox.")
    return Owner(thread, identity, generation, pid, proc_start, started)


def current_owner(client: IdentityClient, thread: str, identity: str) -> Owner:
    """A second process can bind this same thread while the original holder stays live."""
    owner = verify_owner(thread, identity, client.show(identity), this_host(), os_start_time)
    sid = thread_session_id(thread)
    index = client.session(sid)
    if (index.get("session_id") != sid or index.get("identity") != identity
            or index.get("state") != "live" or index.get("liveness") != "live"
            or any(type(index.get(k)) is not int or index[k] != owner.generation
                   for k in ("generation", "current_generation"))):
        raise WakeError("The current session index disagrees with the mailbox binding. Check tuple_subscriptions.")
    return owner


def _nx_version() -> str:
    from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415

    try:
        return version("conexus")
    except PackageNotFoundError:
        return "unknown"


#: The lock is one byte at offset 0 (``nexus._locking``): the holder's record starts after it, so a second process can read it
#: on Windows, where a byte-range lock also blocks reads.
_RECORD_AT = 1


def _write_holder(fd: int, text: str) -> None:
    os.ftruncate(fd, _RECORD_AT)
    os.lseek(fd, _RECORD_AT, os.SEEK_SET)
    os.write(fd, text.encode("ascii", "replace"))


def _refusal(path: Path) -> str:
    """Who holds the lock, from the record the holder wrote. A holder from an nx that wrote none is an older one."""
    try:
        with path.open("rb") as stream:
            stream.seek(_RECORD_AT)
            fields = stream.read(128).decode("ascii", "replace").split()
    except OSError:
        fields = []
    if len(fields) == 2 and fields[0].isdigit():
        return (f"A watcher is already armed for this thread (pid {fields[0]}, nx {fields[1]}). Stop it; "
                "after an upgrade start it again so it sends the current notice.")
    return ("A watcher is already armed for this thread. It left no pid record, so an older nx started it. Stop it "
            "and start it again so it sends the current notice.")


@contextmanager
def exclusive(directory: Path, thread: str) -> Iterator[None]:
    """Only one foreground watcher per local thread. Keep the sentinel inode across exits.

    The holder writes its pid and nx version after the lock byte, so a refusal can name it.
    """
    make_user_dir(directory)
    path = directory / f"codex-wake-{thread}.lock"
    fd = open_private(path, os.O_WRONLY | os.O_CREAT)
    try:
        try:
            lock_fd(fd, blocking=False)  # lifecycle-gate-allow: one foreground watcher per Desktop thread, no daemon election
        except BlockingIOError as exc:
            raise WakeError(_refusal(path)) from exc
        try:
            with contextlib.suppress(OSError):
                _write_holder(fd, f"{os.getpid()} {_nx_version()}\n")
            yield
        finally:
            with contextlib.suppress(OSError):
                os.ftruncate(fd, _RECORD_AT)
            unlock_fd(fd)
    finally:
        os.close(fd)


def _check_ready(home: Path) -> str:
    from nexus.db.http_vector_client import _get  # noqa: PLC0415

    try:
        advertised = _get("/version", timeout=REQUEST_SECONDS).get("mailbox_peek_supported")
    except Exception as exc:  # noqa: BLE001 -- any transport failure is one fact: the engine did not answer
        raise WakeError(f"The Nexus engine did not answer ({type(exc).__name__}). Check that it is running, then try again.") from exc
    if advertised is not True:
        raise WakeError("This engine does not advertise owner-checked mailbox_peek.")
    found = codex_doctor.hook_trust(home, time.monotonic() + REQUEST_SECONDS, require_unique=True)
    prompt = [h for h in found[1] if h.event == "UserPromptSubmit"] if found else []
    if len(prompt) != 1 or prompt[0].status != "trusted" or not prompt[0].mailbox_peek:
        raise WakeError("Expected one enabled Conexus plugin, one cached version and a trusted UserPromptSubmit "
                        "mailbox_peek hook. Check nx doctor and the Codex hook review screen.")
    starts = [h for h in found[1] if h.event == "SessionStart"]
    if len(starts) != 1 or starts[0].status != "trusted" or not starts[0].mail_wake_context:
        raise WakeError("Update Conexus and trust its SessionStart hook, then start a fresh Desktop thread or resume it.")
    return starts[0].mail_wake_context


_RELOAD = "Restart Desktop, resume the target and run one normal turn."
_NO_RECEIPT: dict[str, str] = {
    "missing": f"The target thread has no receipt for the installed mail procedure. {_RELOAD} "
               "If it still fails, check the nx-hook on Desktop's PATH.",
    "install": f"The target thread's receipt came from a different nx install (nx was reinstalled, or another nx-hook runs). {_RELOAD}",
    "copy": f"The target thread's receipt came from another copy of the plugin (the plugin was updated). {_RELOAD}",
    "content": f"The target thread's receipt is for an older mail procedure. {_RELOAD}",
}


def _check_thread_ready(home: Path, thread: str) -> None:
    if (why := codex_wake_context.compare(thread, _check_ready(home))) is not None:
        raise WakeError(_NO_RECEIPT[why])


def check(thread: str, identity: str) -> Owner:
    """Verify the installed hooks and the live target without arming or queueing."""
    _check_thread_ready(codex_doctor.codex_home().resolve(), thread)
    _executable()
    try:
        with closing(IdentityClient.from_config(timeout=REQUEST_SECONDS)) as client:
            return current_owner(client, thread, identity)
    except WakeError:
        raise
    except Exception as exc:  # noqa: BLE001 -- an unreachable engine is a message, not a traceback
        raise WakeError(f"The Nexus engine did not answer the live binding check ({type(exc).__name__}). "
                        "Check that it is running, then try again.") from exc


def _executable() -> Path:
    override = os.environ.get(codex_doctor.CODEX_BIN_ENV, "").strip()
    candidates = [Path(override)] if override else list(codex_doctor.MAC_APP_CODEX)
    if not override and (installed := which_off_cwd("codex")):
        candidates.append(Path(installed))
    for candidate in candidates:
        if candidate.is_absolute() and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise WakeError("No runnable Codex CLI found. Set NX_CODEX_BIN to its absolute path.")


def wake_marker(owner: Owner) -> str:
    """A short visible event. The trusted SessionStart hook supplies the handling procedure."""
    return f"Nexus mail arrived for mailbox/{owner.identity} (automated)."


def queue(executable: Path, home: Path, owner: Owner) -> None:
    """No sender, tuple fields, message body or executable instructions from the engine."""
    marker = wake_marker(owner)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("NX_", "NEXUS_"))}
    env["CODEX_HOME"] = str(home)
    run_bounded([str(executable), "queue", "--thread", owner.thread, "--message", marker],
                cwd=home, env=env, stdin=subprocess.DEVNULL,
                timeout=10, check=True, kill_on_interrupt=True)


def _stamp(counts: SubspaceCensus, target: Owner) -> datetime | None:
    if counts.subspace != f"mailbox/{target.identity}" or not counts.claimable_known:
        raise WakeError("The engine did not return a verified mailbox census.")
    if counts.newest_created_at is None:
        if counts.total:
            raise WakeError("Missing mailbox timestamp.")
        return None
    stamp = datetime.fromisoformat(counts.newest_created_at)
    if stamp.tzinfo is None:
        raise WakeError("Mailbox timestamp has no time zone.")
    return stamp


def watch(*, once: bool, timeout: int | None, owner: Callable[[], Owner], census: Callable[[], SubspaceCensus],
          ready: Callable[[], None], enqueue: Callable[[Owner], None], emit: Callable[[str], None],
          clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    """Tail new writes, coalesce a burst and revalidate the target immediately before submission."""
    deadline = clock() + timeout if timeout is not None else float("inf")
    ready()
    target = owner()
    last = _stamp(census(), target)

    def check_binding() -> None:
        if owner() != target:
            raise WakeError("The mailbox binding changed. Verify the recipient before arming again.")

    check_binding()
    emit(f"Armed for new mail to {target.identity}, generation {target.generation}, thread {target.thread}.")
    sent, next_send = 0, clock()
    while (remaining := deadline - clock()) > 0:
        sleep(min(POLL_SECONDS, remaining))
        if clock() >= deadline:
            break
        check_binding()
        counts = census()
        stamp = _stamp(counts, target)
        if stamp is None or (last is not None and stamp <= last):
            continue
        if not counts.oldest_claimable_created_at:
            last = stamp
            continue
        if clock() < next_send:
            continue
        ready()
        check_binding()
        if clock() >= deadline:
            break
        enqueue(target)
        last, next_send = stamp, clock() + COOLDOWN_SECONDS
        sent += 1
        emit("Codex queue admission confirmed. Receipt requires an independent check in the target thread.")
        if once:
            break
    return sent


def run(thread: str, identity: str, *, once: bool, timeout: int | None, emit: Callable[[str], None]) -> int:
    """Run until the first accepted wake with --once, the deadline, interruption or a failure."""
    from nexus import config  # noqa: PLC0415

    home, executable = codex_doctor.codex_home().resolve(), _executable()
    with (
        exclusive(config.nexus_config_dir() / "locks", thread),
        closing(IdentityClient.from_config(timeout=REQUEST_SECONDS)) as client,
        closing(HttpTupleStore(base_url=client.base_url, tenant=client.tenant, timeout=REQUEST_SECONDS)) as store,
    ):
        return watch(once=once, timeout=timeout, emit=emit,
                     ready=lambda: _check_thread_ready(home, thread),
                     owner=lambda: current_owner(client, thread, identity),
                     census=lambda: store.subspace_stats(f"mailbox/{identity}", timeout=REQUEST_SECONDS, single_shot=True),
                     enqueue=lambda target: queue(executable, home, target))
