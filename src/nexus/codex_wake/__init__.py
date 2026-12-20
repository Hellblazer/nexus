# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opt-in, foreground Desktop wake signal. No mailbox credentials cross processes.

The watcher can see only a census. The Desktop thread's existing UserPromptSubmit
hook does the authenticated, generation-fenced mailbox_peek in its own MCP server.
A successful queue submission is not a receipt. Never retry ambiguous submissions.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from nexus import codex_doctor
from nexus import codex_wake_context
from nexus._locking import lock_fd, unlock_fd
from nexus._winsec import make_user_dir, open_private
from nexus.bounded_subprocess import run_bounded
from nexus.db.gateway_backoff import _GATEWAY_RETRY_CODES, _GATEWAY_RETRY_SLEEPS, boot_floor_is_permanent
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.db.t2.records import SubspaceCensus
from nexus.db.t2.tuple_errors import CensusTimeoutError
from nexus.identity.bind_client import IdentityApiError, IdentityClient, IdentityUnavailableError
from nexus.identity.holder import os_start_time, this_host
from nexus.identity.thread_session import thread_session_id
from nexus.util.nx_argv import which_off_cwd

POLL_SECONDS: int = 5
COOLDOWN_SECONDS: int = 30
REQUEST_SECONDS: float = 3.0
_DRAIN_LIMIT: int = 5
_TAIL_BYTES: int = 1024 * 1024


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
    return ("A watcher is already armed for this thread. It left no pid record, so an older Nexus version started it. Stop it "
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


def watcher_status(thread: str) -> str:
    """Report the real lock, never infer liveness from a stale PID record."""
    from nexus import config  # noqa: PLC0415

    path = config.nexus_config_dir() / "locks" / f"codex-wake-{thread}.lock"
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return "No watcher holds the thread lock."
    try:
        try:
            lock_fd(fd, blocking=False)  # lifecycle-gate-allow: nonblocking probe of the existing foreground watcher
        except BlockingIOError:
            return _refusal(path)
        unlock_fd(fd)
        return "No watcher holds the thread lock."
    finally:
        os.close(fd)


def _check_install() -> None:
    from nexus import install_layout, upgrade_finish  # noqa: PLC0415

    generation = upgrade_finish.running_generation()
    if generation is not None and install_layout.is_stale(generation):
        raise WakeError("The installed version of Nexus changed. Verify hooks, reload Desktop and run --idle-only --check before rearming.")


class _ReadUnavailable(WakeError):
    """A transport failure during read-only preflight, never a refusal."""


class _GatewayRead(WakeError):
    """A failed readiness probe, with no response body or credentials."""

    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"The Nexus readiness probe returned HTTP {status}.")


def _read_failure(exc: IdentityApiError | httpx.HTTPStatusError | _GatewayRead) -> tuple[str, int, bool]:
    """Report only the read category and HTTP status, never the URL or response text."""
    if isinstance(exc, _GatewayRead):
        return "readiness", exc.status, True
    if isinstance(exc, IdentityApiError):
        source, status = "identity", exc.status
        body = json.dumps(exc.body) if status == 503 else None
    else:
        source, status = "census", exc.response.status_code
        body = exc.response.content if status == 503 else None
    return source, status, status in _GATEWAY_RETRY_CODES and not boot_floor_is_permanent(body)


def _check_ready(home: Path) -> str:
    from nexus.db.http_vector_client import VectorServiceError, _get  # noqa: PLC0415

    try:
        advertised = _get("/version", timeout=REQUEST_SECONDS).get("mailbox_peek_supported")
    except Exception as exc:  # noqa: BLE001 -- do not expose a credential or response body
        if isinstance(exc, VectorServiceError) and exc.code in _GATEWAY_RETRY_CODES:
            if not boot_floor_is_permanent(json.dumps(exc.engine_body)):
                raise _GatewayRead(exc.code) from exc
        cause = exc.__cause__ if isinstance(exc, VectorServiceError) and exc.code is None else exc
        if isinstance(cause, (URLError, ConnectionError, TimeoutError, httpx.TransportError)) and not isinstance(cause, HTTPError):
            raise _ReadUnavailable("The Nexus engine did not answer. Check the connection and try again.") from exc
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
    "install": f"The target thread's receipt came from a different Nexus install (Nexus was reinstalled, or another nx-hook runs). {_RELOAD}",
    "copy": f"The target thread's receipt came from another copy of the plugin (the plugin was updated). {_RELOAD}",
    "content": f"The target thread's receipt is for an older mail procedure. {_RELOAD}",
}


def _check_thread_ready(home: Path, thread: str) -> None:
    if (why := codex_wake_context.compare(thread, _check_ready(home))) is not None:
        raise WakeError(_NO_RECEIPT[why])


def check(thread: str, identity: str) -> Owner:
    """Verify the installed hooks and the live target without arming or queueing."""
    _check_install()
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


def idle_probe(home: Path, thread: str) -> Callable[[], int | None]:
    """Return the byte offset of the latest idle boundary, or None while busy/unknown.

    Desktop's writer need not be the CLI daemon. Only opt-in watchers inspect the local
    rollout. Inspect the event envelope, never match lifecycle strings in a message.
    The thread UUIDv7 creation date limits discovery to one day's directory.
    """
    uid = UUID(thread)
    if uid.version != 7 or str(uid) != thread:
        raise WakeError("Idle detection needs a local UUIDv7 thread.")
    day = datetime.fromtimestamp((uid.int >> 80) / 1000)
    directory = home / "sessions" / day.strftime("%Y/%m/%d")
    matches = list(directory.glob(f"rollout-*-{thread}.jsonl"))
    if len(matches) != 1 or matches[0].is_symlink() or not matches[0].is_file():
        raise WakeError("Idle detection needs one local rollout for this thread.")
    path = matches[0]
    original = path.stat()

    def probe() -> int | None:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(original, info):
                raise WakeError("The local thread rollout changed. Check the thread before rearming.")
            start = max(0, info.st_size - _TAIL_BYTES - 1)
            stream.seek(start)
            tail = stream.read(_TAIL_BYTES + 1)
            if not tail.endswith(b"\n") or stream.tell() != os.fstat(stream.fileno()).st_size:
                return None
        # Settings and late command completions can follow task_complete. Any
        # other newer record (including a partial/malformed start) defers.
        end = len(tail) - 1
        while end > 0:
            begin = tail.rfind(b"\n", 0, end) + 1
            if not begin and start:
                return None
            try:
                event = json.loads(tail[begin:end])
            except (ValueError, RecursionError):
                return None
            if not isinstance(event, dict) or event.get("type") != "event_msg":
                return None
            payload = event.get("payload")
            if not isinstance(payload, dict):
                return None
            kind = payload.get("type")
            if kind in ("task_complete", "turn_aborted"):
                return start + begin
            item = payload.get("item")
            if kind != "thread_settings_applied" and not (
                kind == "item_completed" and isinstance(item, dict) and item.get("type") == "CommandExecution"
            ):
                return None
            end = begin - 1
        return None

    return probe


def _backlog_progress(previous: SubspaceCensus, current: SubspaceCensus) -> bool:
    """Recognize progress within one burst without repeatedly waking a released head."""
    if current.consumed - previous.consumed >= _DRAIN_LIMIT:
        return True
    if current.oldest_claimable_created_at == previous.oldest_claimable_created_at:
        return False
    # Consumed counts retained rows, so expiry can mask acknowledgments.
    # A full batch gone from the live set and a new head also show progress.
    if previous.total - current.total >= _DRAIN_LIMIT:
        return True
    # A different row can become eligible after the admitted batch left it
    # behind on lease or delay. The creation watermark will not change.
    return current.claimed + current.delayed < previous.claimed + previous.delayed


def _lease_backed(url: str) -> bool:
    from nexus.config import get_service_url  # noqa: PLC0415
    from nexus.db.service_endpoint import is_loopback_host  # noqa: PLC0415

    return is_loopback_host(urlsplit(url).hostname or "") and not get_service_url() and not os.environ.get("NX_SERVICE_PORT")


def _reservation_path(url: str, tenant: str, home: Path, thread: str, identity: str) -> Path:
    from nexus import config  # noqa: PLC0415

    # The local supervisor's port is ephemeral. Its config directory survives a restart.
    endpoint = "local-supervisor" if _lease_backed(url) else url
    scope = json.dumps([endpoint, tenant, str(home), thread, identity]).encode()
    return config.nexus_config_dir() / "locks" / f"codex-wake-{hashlib.sha256(scope).hexdigest()}.json"


def _check_endpoint(url: str) -> None:
    from nexus.db.service_endpoint import resolve_service_endpoint  # noqa: PLC0415

    try:
        current, _ = resolve_service_endpoint()
    except Exception as exc:  # noqa: BLE001 -- no credential details
        raise _ReadUnavailable("Cannot resolve the Nexus endpoint.") from exc
    if current.rstrip("/") != url:
        raise WakeError("The Nexus endpoint changed. Verify the thread and rearm with --idle-only --catch-up.")


@contextmanager
def _reserve(path: Path, counts: SubspaceCensus, turn: int | None) -> Iterator[Path]:
    """Record before submission under the thread lock. A crash is an ambiguous submission."""
    fields = [counts.newest_created_at, counts.oldest_claimable_created_at, counts.total,
              counts.claimed, counts.delayed, counts.consumed, turn, time.time()]
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(json.dumps(fields).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def _restore(path: Path, target: Owner) -> tuple[SubspaceCensus | None, int | None, float]:
    try:
        with path.open("rb") as stream:
            stamp, head, total, claimed, delayed, consumed, turn, when = json.loads(stream.read(1024))
        if (any(type(n) is not int or n < 0 for n in (total, claimed, delayed, consumed))
                or (turn is not None and (type(turn) is not int or turn < 0))
                or type(when) is not float or not 0 < when < float("inf")
                or not isinstance(head, str) or datetime.fromisoformat(head).tzinfo is None
                or not isinstance(stamp, str) or datetime.fromisoformat(stamp).tzinfo is None):
            raise ValueError
        previous = SubspaceCensus(f"mailbox/{target.identity}", total, total - claimed, claimed, 0, consumed, 0,
                                  None, stamp, delayed=delayed, oldest_claimable_created_at=head, claimable_known=True)
        return previous, turn, max(0.0, COOLDOWN_SECONDS - max(0.0, time.time() - when))
    except FileNotFoundError:
        return None, None, 0.0
    except (TypeError, ValueError, OSError, OverflowError) as exc:
        raise WakeError("Cannot verify the previous wake reservation. Check the thread and mailbox before retrying.") from exc


def watch(*, once: bool, timeout: int | None, owner: Callable[[], Owner], census: Callable[[], SubspaceCensus],
          ready: Callable[[], None], enqueue: Callable[[Owner], None], emit: Callable[[str], None],
          idle_turn: Callable[[], int | None] | None = None,
          reservation: Path | None = None, catch_up: bool = False,
          clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    """Tail new writes, coalesce a burst and revalidate the target immediately before submission."""
    if catch_up and (idle_turn is None or reservation is None):
        raise WakeError("Catching up requires --idle-only and a local wake reservation.")
    _check_install()
    deadline = clock() + timeout if timeout is not None else float("inf")
    ready()
    target = owner()
    initial = census()
    last = _stamp(initial, target)
    previous, boundary, cooldown = _restore(reservation, target) if reservation else (None, None, 0.0)
    admitted = None
    if catch_up and initial.total:
        admitted = previous
        last = _stamp(previous, target) if previous else None

    def check_binding() -> None:
        _check_install()
        if owner() != target:
            raise WakeError("The mailbox binding changed. Wait for a live binding, verify tuple_subscriptions and rearm with --idle-only --catch-up.")

    def eligible(snapshot: SubspaceCensus, watermark: datetime) -> bool:
        # A retained acknowledgment advances the watermark even when the
        # only claimable row is exactly the head we already signalled.
        if admitted and snapshot.oldest_claimable_created_at == admitted.oldest_claimable_created_at:
            if snapshot.available - snapshot.delayed == 1:
                return False
        return watermark != last or bool(idle_turn and admitted and _backlog_progress(admitted, snapshot))

    check_binding()
    mode = "idle-only" if idle_turn else "mailbox only"
    if catch_up:
        mode += ", including pending mail"
    emit(f"Armed for new mail to {target.identity}, generation {target.generation}, thread {target.thread} ({mode}).")
    sent, next_send = 0, clock() + cooldown
    last_turn = boundary
    interrupted = False
    deferred = False
    delays = (POLL_SECONDS, *_GATEWAY_RETRY_SLEEPS)
    attempt = 0
    while (remaining := deadline - clock()) > 0:
        # Retry the entire read cycle with the original binding and watermark.
        # A successful poll, even an empty or deferred one, restores normal pacing.
        sleep(min(delays[attempt], remaining))
        previous_attempt, attempt = attempt, 0
        if clock() >= deadline:
            break
        try:
            check_binding()
            counts = census()
            stamp = _stamp(counts, target)
            if stamp is None or (last is not None and stamp < last):
                continue
            if not counts.oldest_claimable_created_at:
                # A lease or delay can make an unannounced arrival disappear for one
                # poll. It can return without a new creation timestamp.
                if idle_turn and (counts.claimed or counts.delayed):
                    continue
                last = stamp
                admitted = None
                continue
            if not eligible(counts, stamp):
                continue
            if clock() < next_send:
                continue
            turn = idle_turn() if idle_turn else None
            if idle_turn and (turn is None or turn == last_turn):
                if not deferred:
                    emit("Wake deferred pending a new idle turn. If Desktop is already idle, check mail and the local rollout.")
                    deferred = True
                continue
            ready()
            check_binding()
            if idle_turn:
                fresh = census()
                fresh_stamp = _stamp(fresh, target)
                check_binding()
                if fresh_stamp is None or fresh_stamp < stamp or fresh.oldest_claimable_created_at != counts.oldest_claimable_created_at:
                    continue
                if not eligible(fresh, fresh_stamp):
                    continue
                if idle_turn() != turn:
                    continue
                counts, stamp = fresh, fresh_stamp
            if reservation:
                with _reserve(reservation, counts, turn) as staged:
                    # Flush first. Revalidate after the potentially slow I/O and publish
                    # only a decision we are about to attempt.
                    latest = census()
                    newest = _stamp(latest, target)
                    check_binding()
                    # Appends behind this same head must not starve a busy mailbox.
                    if (newest is None or newest < stamp or latest.oldest_claimable_created_at != counts.oldest_claimable_created_at
                            or not eligible(latest, newest) or (idle_turn and idle_turn() != turn) or clock() >= deadline):
                        continue
                    staged.replace(reservation)
        except (IdentityApiError, httpx.HTTPStatusError, _GatewayRead) as exc:
            source, status, retry = _read_failure(exc)
            if not retry or previous_attempt == 0:
                action = "Retrying with backoff" if retry else "Stopping"
                emit(f"{datetime.now(UTC).isoformat()} Nexus {source} read returned HTTP {status}. {action}.")
            if not retry:
                raise
            attempt = min(previous_attempt + 1, len(delays) - 1)
            continue
        except (CensusTimeoutError, httpx.TransportError, IdentityUnavailableError, _ReadUnavailable):
            # Only reads may be retried. Never replay a possibly accepted queue command.
            if not interrupted:
                emit("Nexus read unavailable. Deferring delivery until the original binding can be verified.")
                interrupted = True
            continue
        interrupted = False
        if reservation is None and clock() >= deadline:
            break
        enqueue(target)
        deferred = False
        admitted, last_turn = counts, turn
        last, next_send = stamp, clock() + COOLDOWN_SECONDS
        sent += 1
        emit("Codex queue admission confirmed. Receipt requires an independent check in the target thread.")
        if once:
            break
    return sent


def run(thread: str, identity: str, *, once: bool, timeout: int | None, emit: Callable[[str], None],
        idle_only: bool = False, catch_up: bool = False) -> int:
    """Run until the first accepted wake with --once, the deadline, interruption or a failure."""
    from nexus import config  # noqa: PLC0415

    if not once and not idle_only:
        raise WakeError("Continuous watching requires --idle-only to check the target thread's local session log.")
    home, executable = codex_doctor.codex_home().resolve(), _executable()
    with (
        exclusive(config.nexus_config_dir() / "locks", thread),
        closing(IdentityClient.from_config(timeout=REQUEST_SECONDS)) as client,
        closing(HttpTupleStore(base_url=client.base_url, tenant=client.tenant, timeout=REQUEST_SECONDS)) as store,
    ):
        reservation = _reservation_path(client.base_url, client.tenant, home, thread, identity)
        local = _lease_backed(client.base_url)

        def bound_owner() -> Owner:
            if local:
                _check_endpoint(client.base_url)
            return current_owner(client, thread, identity)

        return watch(once=once, timeout=timeout, emit=emit, reservation=reservation, catch_up=catch_up,
                     idle_turn=idle_probe(home, thread) if idle_only else None,
                     ready=lambda: _check_thread_ready(home, thread),
                     owner=bound_owner,
                     census=lambda: store.subspace_stats(f"mailbox/{identity}", timeout=REQUEST_SECONDS, single_shot=True),
                     enqueue=lambda target: queue(executable, home, target))
