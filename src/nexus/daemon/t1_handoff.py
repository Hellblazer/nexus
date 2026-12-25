# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-d76vc: the T1 session-handoff marker — closes the aj564 split-brain.

The MCP server's T1 scope is frozen at process spawn (docs/architecture.md
§ T1's three scopes): it samples the transcript's session id once and has
no protocol channel to learn that ``/clear`` or ``/resume`` swapped the
session id out from under it. This module is the shared primitive both
halves of the fix consume:

* The SessionStart hook (``nexus.hooks.session_start``, source=clear|resume)
  WRITES a marker naming the new session id for each live MCP server
  sibling of the same claude process (:func:`write_handoff_marker`).
* The MCP lifespan's handoff watcher (``nexus.mcp.core``) CLAIMS and
  processes it (:func:`claim_handoff_marker`, :func:`read_claimed_marker`,
  :func:`consume_claimed_marker`).

Authentication (MUST-HOLD rn3wo.1, never-share-identity): a marker's
filename is keyed on the TARGET mcp_pid, and its payload carries the
CLAIMED claude_pid ancestor. Neither side trusts the file alone --
the writer only ever writes a marker for an mcp_pid it already found by
walking process ancestry FROM its own claude_pid (see
``nexus.session.find_mcp_sibling_pids``), and the reader independently
re-derives its own claude ancestor and rejects any marker whose claimed
claude_pid does not match (see ``nexus.mcp.core``'s handoff-watch tick).
This module itself does no ancestry verification -- it is pure file I/O
plus structural validation (well-formed JSON, required fields present).
(code-review-expert pass 1, SUGGESTION: this ancestry check prevents
ACCIDENTAL cross-session collision between two legitimate concurrent
hooks -- it is not a defense against a malicious co-resident same-UID
process that calls :func:`write_handoff_marker` directly with a
``claude_pid`` it read via ``ps``. That matches the codebase's existing
same-UID-is-trusted posture for T1 tokens elsewhere (``nexus.db.t1``),
not a new hole this module introduces.)

RDR-253 Step 3 extends the payload: on ``clear``, ``resume`` and ``fork`` the hook also names the identity it bound,
its generation and the path of the process's token file (never the token), which the MCP server's identity lease
adopts (:mod:`nexus.mcp.identity_lease`). The fields are absent when the hook bound nothing.

Live marker file: ``<config_dir>/t1_handoff.<mcp_pid>``, mode 0600 (same
sensitivity posture as the T1 session lease files in ``nexus.db.t1`` --
the marker names a session id, not a secret, but the file lives in the
user-private config dir regardless), atomic temp-file + ``os.replace``
publish so a concurrent reader never observes a torn write. Every replace
goes through :func:`nexus.daemon.replace_guard.replace_with_retry`: on Windows
a scanner or indexer briefly holding a file makes ``os.replace`` raise
``PermissionError``, which is retried a bounded number of times and is never
read as "no marker". A claim that stays blocked leaves the live marker for
the next tick; a CLAIMED file that cannot be read is kept (never deleted as
malformed) and handed back by the next claim.

Claimed marker file (nexus-d76vc fix-round, code-review-expert pass 1
IMPORTANT/TOCTOU finding): ``<config_dir>/t1_handoff.claimed.<mcp_pid>``.
The watcher's mint-or-borrow re-lease can block for a while (flock +
HTTP); the ORIGINAL shape (read the live marker, process it, then
unconditionally unlink whatever is CURRENTLY at the live path) silently
dropped a second ``/clear`` that landed a fresh marker at the live path
mid-tick. :func:`claim_handoff_marker` closes that window with ONE atomic
rename of the live marker to the claimed path, done BEFORE any parsing;
the watcher then only ever reads/deletes the claimed copy, so a
concurrent fresh write to the live name survives untouched and gets its
own tick.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

import structlog
from nexus._winsec import make_user_dir
from nexus.daemon.replace_guard import ReplaceBlockedError, replace_with_retry

_log = structlog.get_logger(__name__)

#: Filename prefix; the full live-marker name is ``t1_handoff.<mcp_pid>``.
_HANDOFF_MARKER_PREFIX = "t1_handoff."

#: Filename prefix for the tick-private claimed copy:
#: ``t1_handoff.claimed.<mcp_pid>``. Disjoint from the live prefix by
#: construction (the live name is exactly ``_HANDOFF_MARKER_PREFIX +
#: str(mcp_pid)``, which never contains a literal ``.claimed.`` segment),
#: so a glob for one never matches the other.
_CLAIMED_MARKER_PREFIX = "t1_handoff.claimed."

#: A marker younger than this is never pruned, whatever its pid (nexus-fban1).
STALE_MARKER_AGE_S: float = 24 * 3600.0

#: Seconds slept between attempts to read a CLAIMED file a scanner or indexer
#: briefly holds. Short: the read runs in a worker thread once per tick.
_READ_RETRY_DELAYS_S: tuple[float, ...] = (0.05, 0.1, 0.25)

#: event name -> signature of the error last logged for it. A failure that
#: repeats every watcher tick (5 s) logs once per distinct error until the
#: operation succeeds again (:func:`_clear_logged`).
_LOGGED_ONCE: dict[str, tuple[object, ...]] = {}


def _error_fields(exc: BaseException) -> dict[str, object]:
    """The class and OS error codes of *exc*, never its text.

    :class:`~nexus.daemon.replace_guard.ReplaceBlockedError` carries an install
    remedy ("Stop the storage service ...") that is wrong for a handoff marker,
    so a blocked replace reports the ``PermissionError`` it was chained from.
    """
    cause = exc.__cause__ if isinstance(exc, ReplaceBlockedError) and exc.__cause__ else exc
    return {
        "error_class": type(cause).__name__,
        "errno": getattr(cause, "errno", None),
        "winerror": getattr(cause, "winerror", None),
    }


def _warn_once(event: str, exc: BaseException, **fields: object) -> None:
    error = _error_fields(exc)
    signature = tuple(error.values())
    if _LOGGED_ONCE.get(event) == signature:
        return
    _LOGGED_ONCE[event] = signature
    _log.warning(event, **fields, **error)


def _clear_logged(event: str) -> None:
    _LOGGED_ONCE.pop(event, None)


def handoff_marker_path(mcp_pid: int, config_dir: Path) -> Path:
    """Return the LIVE marker path for *mcp_pid* under *config_dir*."""
    return Path(config_dir) / f"{_HANDOFF_MARKER_PREFIX}{mcp_pid}"


def claimed_marker_path(mcp_pid: int, config_dir: Path) -> Path:
    """Return the tick-private CLAIMED marker path for *mcp_pid*."""
    return Path(config_dir) / f"{_CLAIMED_MARKER_PREFIX}{mcp_pid}"


@dataclass(frozen=True)
class HandoffMarker:
    """A parsed, structurally-valid (but NOT yet ancestry-verified) marker."""

    new_session_id: str
    claude_pid: int
    written_at: float
    #: RDR-253 Step 3: the identity the hook bound, its generation and the path of the token file (never the
    #: token). None for a marker written before the identity binding, or by a hook that bound nothing.
    identity: str | None = None
    generation: int | None = None
    token_file: str | None = None


def _payload(new_session_id: str, claude_pid: int, written_at: float, identity: str | None, generation: int | None,
             token_file: str | None) -> bytes:
    """The marker's JSON. The identity fields are present only when the hook bound an identity."""
    body: dict = {"new_session_id": new_session_id, "claude_pid": claude_pid, "written_at": written_at}
    if identity is not None:
        body["identity"] = identity
        body["generation"] = generation
        body["token_file"] = token_file
    return json.dumps(body).encode("utf-8")


def write_handoff_marker(
    mcp_pid: int,
    *,
    new_session_id: str,
    claude_pid: int,
    config_dir: Path,
    clock: Callable[[], float] = time.time,
    identity: str | None = None,
    generation: int | None = None,
    token_file: str | None = None,
    platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    replace: Callable[[str | os.PathLike[str], str | os.PathLike[str]], object] = os.replace,
) -> None:
    """Publish a handoff marker for *mcp_pid* at the LIVE path.

    Called ONLY by a writer that has already verified *mcp_pid* is a live
    ``nx-mcp``/``nx-mcp-catalog`` child of *claude_pid* (see
    ``nexus.session.find_mcp_sibling_pids`` and
    ``nexus.hooks._write_t1_handoff_markers``) -- this function itself
    performs no ancestry check, it only writes what it is told.

    Atomic (temp-file + ``os.replace``), mode 0600. Overwrites any prior
    unconsumed marker for the same pid (last writer wins -- a rapid
    clear-then-resume before the watcher's next tick should hand off to
    the LATEST session id, not queue stale ones).

    NOT used for the watcher's mint-failure reinstate path (nexus-d76vc
    fix-round 2, code-review-expert IMPORTANT finding): an earlier
    revision of this docstring claimed the reinstate case was covered
    "symmetrically" by this same last-write-wins policy -- that framing
    was backwards. The reinstate write happens CHRONOLOGICALLY AFTER a
    concurrent newer marker (the mint failure that triggers a reinstate
    takes real wall-clock time), so unconditional last-write-wins would
    make the STALE reinstated marker clobber the newer one -- silent data
    loss, the same class the claim-first design exists to prevent, just
    relocated to this call site. See :func:`write_handoff_marker_if_absent`
    for the reinstate-specific primitive that closes this instead.
    """
    config_dir = Path(config_dir)
    make_user_dir(config_dir)
    path = handoff_marker_path(mcp_pid, config_dir)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    payload = _payload(new_session_id, claude_pid, clock(), identity, generation, token_file)
    try:
        fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        # On Windows a scanner briefly holding the live marker makes the replace
        # raise PermissionError: retried, then ReplaceBlockedError.
        replace_with_retry(tmp, path, platform=platform, sleep=sleep, replace=replace)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _log.info(
        "t1_handoff_marker_written",
        mcp_pid=mcp_pid,
        new_session_id=new_session_id,
        claude_pid=claude_pid,
    )


def write_handoff_marker_if_absent(
    mcp_pid: int,
    *,
    new_session_id: str,
    claude_pid: int,
    config_dir: Path,
    clock: Callable[[], float] = time.time,
    identity: str | None = None,
    generation: int | None = None,
    token_file: str | None = None,
) -> bool:
    """Publish a handoff marker at the LIVE path ONLY if none exists there.

    Used EXCLUSIVELY by the watcher's mint-failure reinstate path
    (``nexus.mcp.core._t1_handoff_tick``, nexus-d76vc fix-round 2,
    code-review-expert IMPORTANT finding). A reinstate is republishing a
    marker the watcher already claimed (renamed away from the live path)
    and then failed to process -- by the time the reinstate runs, a
    concurrent SessionStart hook may already have published a NEWER
    marker at the live path (a second ``/clear`` landing while the mint
    was failing/in-flight). That newer marker is, by construction, more
    truthful than the stale one this call would otherwise republish, and
    must win -- the OPPOSITE of :func:`write_handoff_marker`'s ordinary
    last-write-wins policy, which is correct for a genuine writer (whose
    own write IS always the newest truth at the moment it happens) but
    wrong here (the reinstated content is OLDER truth, arriving late).

    Atomicity: writes the payload to a temp file, then publishes via
    ``os.link`` (a hardlink) rather than ``os.replace`` -- ``os.link``
    FAILS with ``FileExistsError`` if the destination already exists
    instead of silently overwriting it, giving a true no-clobber publish
    with no separate exists-check-then-write window (no TOCTOU: the
    kernel makes the "does it exist" check and the "create it" action
    one atomic operation). The temp file is unlinked afterward either way
    -- on success it is now a second (throwaway) name for the same inode
    the live path also references; on failure it is simply discarded.

    Returns ``True`` if this call's marker was published (the live path
    was empty), ``False`` if a marker already existed there and was left
    COMPLETELY untouched.
    """
    config_dir = Path(config_dir)
    make_user_dir(config_dir)
    path = handoff_marker_path(mcp_pid, config_dir)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.reinstate.tmp")
    payload = _payload(new_session_id, claude_pid, clock(), identity, generation, token_file)
    fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    try:
        os.link(str(tmp), str(path))
    except FileExistsError:
        return False
    finally:
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
    _log.info(
        "t1_handoff_marker_reinstated",
        mcp_pid=mcp_pid,
        new_session_id=new_session_id,
        claude_pid=claude_pid,
    )
    return True


def _parse_marker_bytes(raw: str) -> HandoffMarker | None:
    """Structural validation shared by the live and claimed read paths.

    Returns ``None`` for malformed JSON, missing/wrong-typed fields, or
    an empty ``new_session_id`` -- fail-safe, never fail-open (the
    caller must never re-lease onto a bogus value just because SOME file
    was present). Ancestry (does ``claude_pid`` actually match the
    reader's own parentage?) is NOT checked here -- that is the caller's
    job, using its own independently-derived claude ancestor, never this
    field alone.
    """
    try:
        data = json.loads(raw)
        new_session_id = data["new_session_id"]
        claude_pid = data["claude_pid"]
        written_at = data["written_at"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    if not isinstance(new_session_id, str) or not new_session_id.strip():
        return None
    if not isinstance(claude_pid, int) or isinstance(claude_pid, bool):
        return None
    try:
        written_at = float(written_at)
    except (TypeError, ValueError):
        return None
    identity = data.get("identity")
    generation = data.get("generation")
    token_file = data.get("token_file")
    return HandoffMarker(
        new_session_id=new_session_id.strip(),
        claude_pid=claude_pid,
        written_at=written_at,
        identity=identity if isinstance(identity, str) and identity else None,
        generation=generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
        token_file=token_file if isinstance(token_file, str) and token_file else None,
    )


def read_handoff_marker(mcp_pid: int, config_dir: Path) -> HandoffMarker | None:
    """Read + structurally validate the LIVE marker for *mcp_pid*.

    Non-consuming (unlike the claim/read/consume triad below) -- used by
    tests and by any caller that only needs to OBSERVE whether a live
    marker is currently present, without claiming it. Production re-lease
    processing goes through :func:`claim_handoff_marker` +
    :func:`read_claimed_marker` instead (see module docstring).
    """
    path = handoff_marker_path(mcp_pid, Path(config_dir))
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    except UnicodeDecodeError:
        # nexus-cd1k0.6 finding (12): a UnicodeDecodeError is a ValueError
        # subclass, not an OSError, so the OSError clause above never caught
        # it -- a non-UTF-8 marker raised straight out of this function
        # instead of reading as the "malformed marker" its caller already
        # handles.
        return None
    return _parse_marker_bytes(raw)


def consume_handoff_marker(mcp_pid: int, config_dir: Path) -> None:
    """Best-effort, idempotent delete of the LIVE marker for *mcp_pid*."""
    path = handoff_marker_path(mcp_pid, Path(config_dir))
    try:
        path.unlink()
    except OSError:
        pass


def prune_dead_handoff_markers(
    config_dir: Path,
    *,
    now: float | None = None,
    alive: Callable[[int], bool] | None = None,
) -> list[str]:
    """Delete the markers (live and claimed) whose MCP server has exited: older than :data:`STALE_MARKER_AGE_S` by mtime
    and naming a pid that is not running. Nothing else ever removes the marker of a server that died before its next
    tick. A pid the system gave to another process within the day simply keeps its marker (accepted: the watcher's own
    checks make such a marker inert). A name that does not end in a pid is left alone. Returns the names removed; never
    raises. *now* and *alive* are seams; by default the wall clock and the repository's one pid probe."""
    if alive is None:
        from nexus.daemon.service_registry import pid_alive  # noqa: PLC0415 — the one liveness probe; a heavy module, deferred

        alive = pid_alive
    moment = time.time() if now is None else now
    removed: list[str] = []
    try:
        markers = list(Path(config_dir).glob(f"{_HANDOFF_MARKER_PREFIX}*"))
    except OSError:
        return removed
    for path in markers:
        claimed = path.name.startswith(_CLAIMED_MARKER_PREFIX)
        suffix = path.name.removeprefix(_CLAIMED_MARKER_PREFIX if claimed else _HANDOFF_MARKER_PREFIX)
        if not suffix.isdecimal():
            continue
        try:
            if moment - path.stat().st_mtime > STALE_MARKER_AGE_S and not alive(int(suffix)):
                path.unlink()
                removed.append(path.name)
        except (OSError, OverflowError):
            continue
    return removed


def claim_handoff_marker(
    mcp_pid: int,
    config_dir: Path,
    *,
    platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    replace: Callable[[str | os.PathLike[str], str | os.PathLike[str]], object] = os.replace,
) -> Path | None:
    """Atomically claim the live marker for *mcp_pid*, or return ``None``.

    Renames the LIVE marker to the tick-private CLAIMED path in ONE
    atomic ``os.replace`` call -- there is no separate
    exists-then-read-then-delete window in which a second write to the
    live name (a second ``/clear`` landing mid-tick, while the watcher is
    still processing the first marker's blocking mint) could be silently
    dropped by an unconditional unlink of "whatever is on disk now". The
    caller processes ONLY the returned claimed path; a fresh write to the
    live name during that processing survives untouched and gets its own
    tick.

    Returns ``None`` (no claim made, no side effect) when there is no
    live marker (``FileNotFoundError`` on the source) -- the overwhelmingly
    common per-tick case, so this must stay silent for callers to treat
    identically to "nothing to do". Any prior unconsumed CLAIMED file
    (e.g. left by a crashed tick) is overwritten by a new claim -- it
    was already in an indeterminate, partially-processed state from an
    incarnation that never finished, so this is not a new loss. With NO
    live marker, an unconsumed CLAIMED file is returned instead of
    ``None``: it is the marker a tick kept because it could not read it
    (:func:`read_claimed_marker_retrying`), and the next tick retries it.

    The replace goes through :func:`nexus.daemon.replace_guard.replace_with_retry`:
    on Windows a ``PermissionError`` (a scanner or indexer briefly holding the
    CLAIMED file) is retried a bounded number of times. A replace still
    blocked after that is NOT the no-marker case: it is logged as
    ``t1_handoff_claim_blocked`` (error class and errno, once per distinct
    error until a claim goes through) and ``None`` is returned; the live
    marker stays where it is, so the next tick claims it. The keyword
    arguments are the platform, sleep and replace seams of
    ``replace_with_retry``.
    """
    config_dir = Path(config_dir)
    src = handoff_marker_path(mcp_pid, config_dir)
    dst = claimed_marker_path(mcp_pid, config_dir)
    try:
        replace_with_retry(src, dst, platform=platform, sleep=sleep, replace=replace)
    except FileNotFoundError:
        _clear_logged("t1_handoff_claim_blocked")
        # No live marker. A CLAIMED file still on disk is one a tick kept
        # because it could not read it: hand it back so the handoff retries.
        return dst if dst.exists() else None
    except OSError as exc:
        # Includes ReplaceBlockedError: on Windows the retries ran out while a
        # scanner or indexer held the CLAIMED file. Not "no marker": the live
        # marker is still in place, so the next tick claims it again. Logged
        # once per distinct error, not every tick.
        _warn_once("t1_handoff_claim_blocked", exc, src=str(src), dst=str(dst))
        return None
    _clear_logged("t1_handoff_claim_blocked")
    return dst


def _read_text(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def read_claimed_marker_retrying(
    claimed_path: Path,
    *,
    sleep: Callable[[float], None] = time.sleep,
    read_text: Callable[[Path], str] | None = None,
) -> HandoffMarker | None:
    """Read a CLAIMED marker, telling an unreadable file from a malformed one.

    Returns the marker, or ``None`` when the content is malformed (the caller
    consumes it, as before). An ``OSError`` on the read (on Windows a scanner
    or indexer holding the file: a sharing violation) is retried briefly and,
    if it persists, RAISED after one warning per distinct error
    (``t1_handoff_claimed_unreadable``). This function never deletes: the
    caller keeps the file, and :func:`claim_handoff_marker` hands it back on
    the next tick. Blocking, so the watcher runs it in a worker thread.
    """
    for attempt in range(len(_READ_RETRY_DELAYS_S) + 1):
        try:
            raw = (read_text or _read_text)(claimed_path)
        except UnicodeDecodeError:
            return None
        except OSError as exc:
            if attempt < len(_READ_RETRY_DELAYS_S):
                sleep(_READ_RETRY_DELAYS_S[attempt])
                continue
            _warn_once("t1_handoff_claimed_unreadable", exc, path=str(claimed_path))
            raise
        _clear_logged("t1_handoff_claimed_unreadable")
        return _parse_marker_bytes(raw)
    raise AssertionError("unreachable")  # pragma: no cover


async def claim_and_read_handoff_marker(
    mcp_pid: int, config_dir: Path,
) -> tuple[Path, HandoffMarker | None] | None:
    """The watcher's claim-then-read step, off the event loop.

    Both calls block (a blocked Windows replace sleeps up to ~3.9 s in its
    retries, an unreadable file ~0.4 s), and the loop serves every tool call of
    the MCP server. Returns ``None`` when there is nothing to process this tick:
    no marker, a claim still blocked, or a claimed file that cannot be read yet
    (kept on disk, never deleted; the next claim hands it back). Otherwise
    ``(claimed_path, marker)`` where *marker* is ``None`` for malformed content,
    which the caller consumes.
    """
    import asyncio  # noqa: PLC0415 - stdlib, kept local so importing this module stays cheap

    claimed = await asyncio.to_thread(claim_handoff_marker, mcp_pid, config_dir)
    if claimed is None:
        return None
    try:
        return claimed, await asyncio.to_thread(read_claimed_marker_retrying, claimed)
    except OSError:
        return None


def read_claimed_marker(claimed_path: Path) -> HandoffMarker | None:
    """Read + structurally validate a CLAIMED marker file at *claimed_path*.

    Same validation as :func:`read_handoff_marker`, operating on the
    exact path :func:`claim_handoff_marker` returned rather than
    recomputing a path from an mcp_pid. An ``OSError`` reads as ``None``
    here, indistinguishable from malformed content: the watcher uses
    :func:`read_claimed_marker_retrying` instead.
    """
    try:
        raw = Path(claimed_path).read_text(encoding="utf-8")
    except OSError:
        return None
    except UnicodeDecodeError:
        # nexus-cd1k0.6 finding (12): same gap as read_handoff_marker above,
        # with a worse consequence here -- this file has already been
        # claimed (renamed off the live path), so an uncaught raise here
        # meant the caller's malformed-marker handling (which calls
        # consume_claimed_marker on a None return) never ran, and the
        # claimed file was left on disk forever.
        return None
    return _parse_marker_bytes(raw)


def consume_claimed_marker(claimed_path: Path) -> None:
    """Best-effort, idempotent delete of a CLAIMED marker file.

    Called on every terminal outcome of processing a claimed marker
    (rejected, or successfully re-leased) -- NEVER on a re-lease failure
    that re-instates the marker at the live path instead (see
    ``nexus.mcp.core._t1_handoff_tick``'s mint-failure handling, which
    calls :func:`write_handoff_marker` then this function, in that
    order, so the live path is never briefly empty).
    """
    try:
        Path(claimed_path).unlink()
    except OSError:
        pass
