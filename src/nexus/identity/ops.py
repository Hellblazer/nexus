# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""What ``nx identity`` does (RDR-253 "Take-over", "Fencing", "Aliases and renames"; Step 4, nexus-hczdo.1.5).

``nexus.commands.identity_cmd`` is the Click layer; this module is the logic, against an :class:`IdentityEnv`: an
engine client, a view of the machine (:class:`~nexus.identity.holder.Processes`), the identity directory and the facts
about the caller's process ancestry. A test passes an env built from a fake registry tree and a stand-in client.

Every function returns the lines to print, or raises :class:`IdentityCommandError` with the reason it refused. The
guards live here so no caller can skip them:

* ``claim --take-over`` runs only from an interactive Claude session (registry ``entrypoint`` ``cli`` or
  ``claude-desktop``; a ``claude -p`` child has ``sdk-cli``), is refused when the holder's process is an ancestor of the
  caller's, and when the caller has no Claude ancestor with a registry file at all (``find_immediate_claude_pid`` falls
  back to the shell itself). It binds the caller's own Claude process as a new generation, writes its token file, then
  closes the caller's previous identity: ``end`` for an ephemeral, ``release`` for a seat.
* ``release`` carries none of those guards and binds nothing: on the holder's host it runs the holder check and is
  refused while the holder runs; for a holder on another host it is refused while the lease is live. It needs the tenant
  credential.
* ``renew`` binds nothing new: it gets the caller's own Claude process a fresh token for the identity its token file
  names, by :func:`~nexus.identity.lapse_rebind.rebind_holder`, and is refused from a plain shell, from a delegated
  child, and when the engine no longer holds that identity for that process.
* ``purge --operator`` is refused for a live identity (and an unheld one, and a lapsed one with no recorded ``gone``); the
  engine enforces the same and audit-logs the rest.
"""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nexus.identity import token_contract
from nexus.identity.binder import reservation_over
from nexus.identity.bind_client import (
    FILE_TOKEN_401_ADVICE, NO_TOKEN_ADVICE, OWN_TOKEN, OWN_TOKEN_401_ADVICE, SCOPE_DATA, IdentityApiError, IdentityClient, IdentityUnavailableError, evidence_body, gone_kwargs,
    RENAME_NEEDS_ENGINE, is_old_engine_seat_refusal, seat_refusal_message,
)
from nexus.identity.delegated import check_dispatcher, sweep_delegated
from nexus.identity.holder import (
    GONE, INTERACTIVE_ENTRYPOINTS, OTHER_HOST, RUNNING, Processes, Verdict, check_holder, holder_process,
    normalise_instant, read_registry_entry,
)
from nexus.identity.lapse_rebind import HolderFacts, NotHolder, identity_label, rebind_holder
from nexus.identity.hostname import bindings_here, describe_host, holder_is_local
from nexus.identity.refusal import engine_said, lapsed_reason, with_renew_hint
from nexus.identity.sweep import already_recorded_gone, clean_local_files, sweep_host
from nexus.identity.token_file import TokenFile, read_token_file, token_path, update_token_file

_ID = re.compile(r"^i[0-9]+$")
SDK_ENTRYPOINT = "sdk-cli"
NX_IDENTITY_TOKEN_ENV = "NX_IDENTITY_TOKEN"
RECENT_ROWS = 5


class IdentityCommandError(Exception):
    """A command refused, or the engine did; the message is what the person reads."""


@dataclass(frozen=True)
class CallerFacts:
    """What the caller knows about its own process tree. *claude_pid* is the nearest ``claude*`` ancestor, which
    ``find_immediate_claude_pid`` replaces with the shell itself when there is none (0 when the chain cannot be walked);
    *ancestors* are the pids above the caller, nearest first."""

    claude_pid: int
    ancestors: tuple[int, ...]


def real_caller_facts() -> CallerFacts:
    from nexus.session import _ppid_of, find_immediate_claude_pid  # noqa: PLC0415 — deferred: heavy import

    chain: list[int] = []
    cur = _ppid_of(os.getpid())
    while cur and cur > 1 and cur not in chain and len(chain) < 64:
        chain.append(cur)
        cur = _ppid_of(cur)
    return CallerFacts(claude_pid=find_immediate_claude_pid(), ancestors=tuple(chain))


def _real_command_name(pid: int) -> str:
    from nexus.session import _command_name_of  # noqa: PLC0415 — deferred: heavy import

    return _command_name_of(pid)


def _real_own_token() -> TokenFile | None:
    """This process's live token, after the session check a fenced write makes: a Bash child started before a cross-seat
    ``/resume`` raises the resolver's ``IdentityConflictError`` rather than send a token that is not its session's."""
    from nexus.identity import token_header  # noqa: PLC0415 — deferred: CLI startup cost

    return token_header.verified_current()


@contextmanager
def _real_board_memory():
    from nexus.commands._helpers import t2_handle  # noqa: PLC0415 — deferred: CLI startup cost

    with t2_handle() as db:
        yield db.memory


@dataclass
class IdentityEnv:
    client: Any
    procs: Processes | Any
    identity_dir: Path
    environ: Mapping[str, str]
    caller: Callable[[], CallerFacts]
    clock: Callable[[], float] = time.time
    client_version: str | None = None
    #: the command name of a pid (``claude`` for a Claude process); "" when unknown. The real one reads the process table.
    command_name: Callable[[int], str] | None = None
    #: opens a T2 memory store (a context manager) for the threads board; None skips the board (a test with none).
    board_memory: Callable[[], AbstractContextManager[Any]] | None = None
    #: this process's own identity token file when it holds a live token (None: it holds none). A data credential makes
    #: and promotes seats through it (RDR-253 option 2); a tenant credential never reads it.
    own_token: Callable[[], TokenFile | None] | None = None

    @property
    def host(self) -> str:
        return self.procs.host

    @classmethod
    def real(cls) -> "IdentityEnv":
        from nexus import config  # noqa: PLC0415
        from nexus.identity.token_file import identity_dir  # noqa: PLC0415

        try:
            client = IdentityClient.from_config()
        except IdentityUnavailableError as exc:
            raise IdentityCommandError(f"no engine to talk to ({exc})") from exc
        try:
            from importlib.metadata import version  # noqa: PLC0415

            client_version: str | None = version("conexus")
        except Exception:  # noqa: BLE001 — a development tree has no installed distribution
            client_version = None
        return cls(client=client, procs=Processes(), identity_dir=identity_dir(config.nexus_config_dir()),
                   environ=os.environ, caller=real_caller_facts, client_version=client_version,
                   command_name=_real_command_name, board_memory=_real_board_memory, own_token=_real_own_token)


# ── engine access ───────────────────────────────────────────────────────────


def _call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except IdentityApiError as exc:
        raise IdentityCommandError(engine_said(exc)) from exc
    except IdentityUnavailableError as exc:
        raise IdentityCommandError(f"the engine is not answering ({exc})") from exc


def find(env: IdentityEnv, ref: str) -> dict[str, Any]:
    """The identity named by a seat name or an id."""
    if _ID.match(ref):
        return dict(_call(env.client.show, ref))
    found = _call(env.client.alias, ref)
    return dict(_call(env.client.show, found["identity"]))


def _name(view: Mapping[str, Any]) -> str:
    return str(view.get("name") or view.get("display_name") or view["id"])


def _holder_line(view: Mapping[str, Any]) -> str:
    holder = view.get("holder")
    if not isinstance(holder, Mapping):
        return "held by no process"
    return f"held by pid {holder.get('pid')} on {describe_host(holder.get('host'))}, process started {holder.get('proc_start')}"


# ── create, promote, rename, purge ──────────────────────────────────────────


#: What an engine's ``identity_token_required`` means for a create: a create names no identity, so no file can stand in.
CREATE_NO_TOKEN = ("no identity token was sent, and in cloud mode a seat is made only through a live session's own identity "
                   "token")


def _seat_call(env: IdentityEnv, call: Callable[[], Any], identity: str | None, *, token_source: str = OWN_TOKEN,
               no_token: str = NO_TOKEN_ADVICE, unauthorized: str = OWN_TOKEN_401_ADVICE) -> Any:
    """:func:`_call` for the seat calls; a data credential's refusals are said in the words of
    :func:`~nexus.identity.bind_client.seat_refusal_message`. A tenant credential's are _call's words, except
    ``bad_created_by``, which is said in the same one line. *token_source*, *no_token* and *unauthorized* word the lines
    that name the caller's token."""
    if getattr(env.client, "scope", None) != SCOPE_DATA:
        try:
            return call()
        except IdentityApiError as exc:
            # bad_created_by is the one refusal a tenant credential's seat call earns for itself; the rest are _call's words
            said = seat_refusal_message(exc, identity) if exc.code == "bad_created_by" else engine_said(exc)
            raise IdentityCommandError(said) from exc
        except IdentityUnavailableError as exc:
            raise IdentityCommandError(f"the engine is not answering ({exc})") from exc
    try:
        return call()
    except IdentityApiError as exc:
        raise IdentityCommandError(seat_refusal_message(exc, identity, token_source=token_source, no_token=no_token,
                                                            unauthorized=unauthorized)) from exc
    except IdentityUnavailableError as exc:
        raise IdentityCommandError(f"the engine is not answering ({exc})") from exc


def _seat_token(env: IdentityEnv, token_file: Path | None = None, *, required: bool = False) -> TokenFile | None:
    """The identity token a seat call carries: none for a tenant credential (its calls are unchanged); for the data
    credential the token file *token_file* names (a session that is not the caller; it wins over the caller's own),
    else the caller's own, which the session check has passed. A file that holds no live token, or *required* with no
    token at all, is refused before any call."""
    if getattr(env.client, "scope", None) != SCOPE_DATA:
        return None
    if token_file is not None:
        record = read_token_file(token_file)
        if record is None or not token_contract.usable(record.token, record.expires_at, now=env.clock()):
            raise IdentityCommandError(f"{token_file} holds no live identity token")
        return record
    from nexus.identity.resolver import IdentityConflictError  # noqa: PLC0415 — deferred, as in own_identity

    try:
        record = env.own_token() if env.own_token is not None else None
    except IdentityConflictError as exc:
        raise IdentityCommandError(str(exc)) from exc
    if record is None and required:
        raise IdentityCommandError(f"{lapsed_reason() or 'this process has no live identity token'}, and in cloud mode a "
                                   "seat is made only through a live session's own identity token")
    return record


def _token_source(token_file: Path | None) -> str:
    return f"the token in {token_file}" if token_file is not None else OWN_TOKEN


def create(env: IdentityEnv, name: str, created_by: str = "sam") -> list[str]:
    token = _seat_token(env, required=True)
    view = _seat_call(env, lambda: env.client.create_seat(name, created_by=created_by, token=token), None,
                      no_token=CREATE_NO_TOKEN)
    stamped = view.get("created_by") or created_by   # in cloud mode the engine stamps identity:<id> from the token
    return [f"created seat {name} ({view['id']}), created by {stamped}"]


def _reserved(name: str) -> None:
    if _ID.match(name):
        raise IdentityCommandError(f"{name!r} is reserved: names that look like identity ids (i<digits>) cannot be aliases")


def promote(env: IdentityEnv, identity: str, name: str, token_file: Path | None = None) -> list[str]:
    _reserved(name)
    token = _seat_token(env, token_file)
    view = _seat_call(env, lambda: env.client.promote(identity, name, token=token), identity,
                      token_source=_token_source(token_file),
                      unauthorized=OWN_TOKEN_401_ADVICE if token_file is None else FILE_TOKEN_401_ADVICE)
    lines = [f"{view['id']} is now the seat {name}"]
    if "board_entries_retitled" in view:
        # Engine 0.1.198 on: the promote retitled the board entry in its own transaction, whoever ran the command, and
        # says what it did. An engine that answered is not second-guessed by a client write.
        if view.get("board_retitle") == "title_taken":
            lines.append(f"board entry keeps its title: an entry titled {name!r} already exists")
        elif view["board_entries_retitled"]:
            lines.append(f"board entry retitled to {name!r}")
        return lines
    # An older engine's promote does not retitle: the client does it, best effort, and only inside the session that
    # owns the entry (the board fence lets nobody else write it).
    if env.board_memory is not None:
        from nexus.identity.board import retitle_entry  # noqa: PLC0415 — deferred: CLI startup cost

        try:
            with env.board_memory() as memory:
                note = retitle_entry(memory, str(view["id"]), name)
        except Exception as exc:  # noqa: BLE001 — the engine promoted: no T2 handle never undoes that
            note = f"board entry not retitled: {type(exc).__name__}: {exc}"
        if note:
            lines.append(note)
    return lines


#: What an engine's ``identity_token_required`` means for a rename: a data credential renames only the seat its own token names.
RENAME_NO_TOKEN = ("no identity token was sent, and in cloud mode a session renames only its own seat, with its own live identity "
                   "token: run it inside the session that holds the seat, or name that session's token file with --token-file")


def rename(env: IdentityEnv, old: str, new: str, token_file: Path | None = None) -> list[str]:
    _reserved(new)
    token = _seat_token(env, token_file)
    try:
        view = _seat_call(env, lambda: env.client.rename(old, new, token=token), old, no_token=RENAME_NO_TOKEN,
                          token_source=_token_source(token_file),
                          unauthorized=OWN_TOKEN_401_ADVICE if token_file is None else FILE_TOKEN_401_ADVICE)
    except IdentityCommandError as exc:
        cause = exc.__cause__
        if (getattr(env.client, "scope", None) == SCOPE_DATA and isinstance(cause, IdentityApiError)
                and is_old_engine_seat_refusal(cause)):
            raise IdentityCommandError(RENAME_NEEDS_ENGINE) from cause
        raise
    retitled = view.get("board_entries_retitled")
    return [f"renamed {view.get('renamed_from', old)} to {new} ({view['id']}); the old name keeps resolving for 7 days"
            + (f", {retitled} board entry retitled" if retitled else "")]


def purge(env: IdentityEnv, ref: str) -> list[str]:
    view = find(env, ref)
    state = view.get("state")
    if state in ("live", "unheld"):
        released = (". Retention removes a released ephemeral identity 30 days after its release, and never a seat."
                    if state == "unheld" else "")
        raise IdentityCommandError(
            f"{view['id']} is {state}: purge removes the state of an ended identity, or of a lapsed one whose holder is "
            f"recorded gone ('nx identity alive' records it){released}")
    if state == "lapsed" and not view.get("gone_at"):
        raise IdentityCommandError(
            f"{view['id']} is lapsed with no recorded gone: a sleeping host may still wake and renew it. "
            f"'nx identity alive', run on the holder's host, records the verdict (in cloud mode from inside a live session "
            f"there, once the holder's 10-minute reservation has passed). Purge itself needs the tenant credential. "
            f"Without one, retention removes an ephemeral or delegated identity 30 days after it lapsed (a gone recorded "
            f"later starts an ephemeral's 30 days again) and never removes a seat.")
    answer = _call(env.client.purge, view["id"])
    return [f"purged {view['id']}: {answer}", *_leftover_notes(env, str(view["id"]), str(view.get("kind") or ""))]


#: The bound on the note read after a purge: the purge has happened, so the read must not hold the command.
_NOTES_READ_TIMEOUT_SECONDS = 5.0


def _leftover_notes(env: IdentityEnv, identity: str, kind: str) -> list[str]:
    """What the purge leaves in T2 project ``identity/<id>`` (GH #1686): the engine's purge does not remove memory notes, and
    a seat's identity notes are permanent (RDR-253), so they stay. The line names them and the read-only command that lists
    them; it names no removal, because no path is offered for one. Only a seat keeps notes (the client refuses an
    ``identity/<id>`` write from an ephemeral or delegated identity), so another kind skips the read. Best effort and
    bounded (one try, a few seconds): the purge is done, so a failed read is a line, never an error."""
    if kind and kind != "seat":
        return []
    from nexus.db.t2.http_memory_store import IDENTITY_PROJECT_PREFIX  # noqa: PLC0415 — deferred: CLI startup cost

    project = f"{IDENTITY_PROJECT_PREFIX}{identity}"
    stay = f"notes in {project} stay (the purge does not remove them)"
    listing = f"list them with: nx memory list -p {project}"
    if env.board_memory is None:
        return [f"{stay}; {listing}"]
    try:
        with env.board_memory() as memory:
            rows = list(memory.list_entries(project=project, timeout=_NOTES_READ_TIMEOUT_SECONDS, retry_read_timeout=False))
    except Exception as exc:  # noqa: BLE001 — the purge is done; no T2 handle never undoes it
        return [f"{stay}; could not read them ({type(exc).__name__}: {exc}); {listing}"]
    if not rows:
        return []
    return [f"{stay}: {', '.join(str(row['title']) for row in rows)}; {listing}"]


# ── show ────────────────────────────────────────────────────────────────────


def own_identity(env: IdentityEnv) -> dict[str, Any] | None:
    """The identity of the caller's own Claude process: the resolver's answer (an explicit delegated token, the
    session id, the process's token file), else the engine's binding for that process."""
    from nexus.identity.resolver import IdentityConflictError, resolve_identity  # noqa: PLC0415

    explicit = (env.environ.get(NX_IDENTITY_TOKEN_ENV) or "").strip()
    if explicit and read_token_file(Path(explicit)) is None:
        # A delegated child whose token file names no identity (a sentinel: its dispatcher made none) holds none. The
        # resolver also answers None here; returning early skips the binding lookup by pid below as well.
        return None
    facts = env.caller()
    claude_pid = facts.claude_pid if facts.claude_pid > 0 else None
    try:
        resolved = resolve_identity(client=env.client, env=env.environ, claude_pid=claude_pid,
                                    sessions_dir=env.procs.sessions_dir, identity_dir=env.identity_dir, host=env.host)
    except IdentityConflictError as exc:
        raise IdentityCommandError(str(exc)) from exc
    except IdentityApiError as exc:
        raise IdentityCommandError(f"{exc.code or exc.status}: {exc.message}") from exc
    if resolved is not None:
        return dict(_call(env.client.show, resolved.identity))
    if claude_pid is None:
        return None
    entry = read_registry_entry(claude_pid, env.procs.sessions_dir)
    if entry is None:
        return None
    for view in _call(bindings_here, env.client, env.host, claude_pid, env.identity_dir):
        holder = view.get("holder") or {}
        if holder.get("pid") == claude_pid and holder.get("started_at") == entry.started_at:
            return dict(view)
    return None


def show_view(env: IdentityEnv, ref: str | None, session: str | None) -> dict[str, Any]:
    if session:
        indexed = _call(env.client.session, session)
        return dict(_call(env.client.show, indexed["identity"]))
    if ref:
        return find(env, ref)
    view = own_identity(env)
    if view is None:
        raise IdentityCommandError("this process holds no identity (it has no bound Claude session ancestor)")
    return view


def show_lines(env: IdentityEnv, view: Mapping[str, Any]) -> list[str]:
    name = view.get("name")
    head = f"{view['id']} {name or '(no alias)'} ({view.get('kind')})"
    if view.get("display_name") and view.get("display_name") != name:
        head += f", display name {view['display_name']}"
    if view.get("parent"):
        head += f", delegated by {view['parent']}"
    from nexus.identity.board import board_title  # noqa: PLC0415 — deferred: CLI startup cost

    title = board_title(identity=str(view["id"]), alias=view.get("name"), display_name=view.get("display_name"))
    lines = [head,
             f"  board title {title}",
             # the entry is found by this line, not by its title (RDR-253 Phase 2; GH #1685)
             f"  board entry first line identity: {view['id']}",
             f"  state {view.get('state')}, liveness {view.get('liveness')}, generation {view.get('generation')}, "
             f"lease {view.get('lease')}",
             f"  {_holder_line(view)}",
             f"  client version {view.get('client_version') or 'unknown'}"]
    if view.get("reserved_until"):
        lines.append(f"  reserved until {view['reserved_until']}")
    rows = _call(env.client.log, view["id"])
    lines.append("  recent binding rows:")
    for row in rows[-RECENT_ROWS:]:
        sid = f" session {row['session_id']}" if row.get("session_id") else ""
        lines.append(f"    #{row.get('seq')} {row.get('event')} generation {row.get('generation')}{sid}")
    if not rows:
        lines.append("    (none)")
    return lines


def _live_unbound(env: IdentityEnv, bound: set[tuple[Any, Any]]) -> list[Any]:
    """Registry entries of Claude processes running on this host that no binding names. A ``claude -p`` child
    (``entrypoint: sdk-cli``) is left out: the identity of a delegated child is bound to its dispatcher's process, and a
    tool-free child has none, so neither would ever carry a binding of its own and each would read as a pre-Phase-1
    client."""
    out: list[Any] = []
    try:
        files = sorted(Path(env.procs.sessions_dir).glob("*.json"))
    except OSError:
        return out
    for path in files:
        if not path.stem.isdigit():
            continue
        pid = int(path.stem)
        entry = read_registry_entry(pid, env.procs.sessions_dir)
        if entry is None or entry.entrypoint == SDK_ENTRYPOINT or not env.procs.alive(pid):
            continue
        started = normalise_instant(env.procs.os_start(pid))
        if entry.proc_start and started and entry.proc_start != started:
            continue  # the pid was reused: the registry file is a dead process's
        if (pid, entry.started_at) not in bound:
            out.append(entry)
    return out


def _recorded_gone(view: Mapping[str, Any]) -> str:
    return ", recorded gone" if already_recorded_gone(view) else ""


def show_all_lines(env: IdentityEnv) -> list[str]:
    """The bindings on this host, the holders already recorded gone among them and marked so, and the live Claude
    processes here that have none (Phase 2's gate reads this: every live process must have a binding at the Step 5
    release or later). A seat whose holder crashed stays visible, and a running process wrongly recorded gone shows as
    bound. The engine has no route that lists unheld seats, so only identities with a holder on this host appear."""
    views = _call(bindings_here, env.client, env.host, None, env.identity_dir, include_gone=True)
    lines = [f"bindings on {describe_host(env.host)}:"]
    bound: set[tuple[Any, Any]] = set()
    for view in views:
        holder = view.get("holder") or {}
        bound.add((holder.get("pid"), holder.get("started_at")))
        state = f"{view.get('state')}{_recorded_gone(view)}"
        lines.append(f"  {view['id']} {_name(view)} ({view.get('kind')}) {state}, generation {view.get('generation')}, "
                     f"pid {holder.get('pid')}, client {view.get('client_version') or 'unknown'}")
    if not views:
        lines.append("  (none)")
    stray = _live_unbound(env, bound)
    if stray:
        lines.append("live Claude processes with no binding:")
        for entry in stray:
            lines.append(f"  pid {entry.pid} {entry.name or '(no name)'} ({entry.entrypoint}), session {entry.session_id}")
    else:
        lines.append("every live Claude process on this host has a binding (claude -p children are not counted)")
    return lines


#: The Step 5 release (conexus 8.5.0, tagged 2026-11-19): RDR-253 Phase 2's gate needs every binding at it or later.
PHASE2_CLIENT_FLOOR = "8.5.0"
#: "Once Phase 1 has run for two weeks" after that tag: the gate opens at the start of 2026-12-03, Munich time.
PHASE2_GATE_OPENS = "2026-12-03T00:00:00+01:00"


def _release(version: Any) -> tuple[int, int, int] | None:
    """``X.Y.Z`` as a tuple; anything else (none, ``unknown``, a pre-release) is None, which the gate reads as below."""
    parts = str(version or "").strip().split(".")
    return tuple(int(p) for p in parts) if len(parts) == 3 and all(p.isdigit() for p in parts) else None  # type: ignore[return-value]


def phase2_gate(env: IdentityEnv, *, floor: str = PHASE2_CLIENT_FLOOR, opens: str = PHASE2_GATE_OPENS,
                now: float | None = None) -> tuple[bool, list[str]]:
    """RDR-253 Phase 2's gate, coded: open only from *opens* (two weeks after the Step 5 tag), when every live Claude
    process on this host (Desktop included; a ``claude -p`` child is not counted, its binding is its dispatcher's) holds
    a binding, and every binding held here whose holder still runs reports a client at *floor* or later. Returns the
    verdict and the lines that say why, ending in ``PHASE2_GATE_OPEN`` or ``PHASE2_GATE_CLOSED``. *now* is a Unix time
    (default the env's clock)."""
    from datetime import datetime  # noqa: PLC0415 — stdlib, only this check needs it

    views = _call(bindings_here, env.client, env.host, None, env.identity_dir, include_gone=True)
    want = _release(floor)
    lines = [f"bindings on {describe_host(env.host)}:"]
    bound: set[tuple[Any, Any]] = set()
    blockers = 0
    at = env.clock() if now is None else now
    if at < datetime.fromisoformat(opens).timestamp():
        blockers += 1
        lines.insert(0, f"too early: Phase 1 runs two weeks after the Step 5 tag, so the gate opens {opens[:10]}")
    for view in views:
        holder = view.get("holder") or {}
        bound.add((holder.get("pid"), holder.get("started_at")))
        if view.get("kind") == "delegated":
            continue  # bound to its dispatcher's process, with no client version of its own: the dispatcher is counted
        version = view.get("client_version")
        have = _release(version)
        pid = holder.get("pid")
        started = normalise_instant(env.procs.os_start(pid)) if isinstance(pid, int) and env.procs.alive(pid) else None
        running = started is not None and (not holder.get("proc_start") or holder["proc_start"] == started)
        low = running and (want is None or have is None or have < want)
        blockers += low
        note = f": below {floor}" if low else "" if running else ": holder not running, not counted"
        lines.append(f"  {view['id']} {_name(view)} ({view.get('kind')}{_recorded_gone(view)}) "
                     f"pid {holder.get('pid')}, client {version or 'unknown'}{note}")
    if not views:
        lines.append("  (none)")
    stray = _live_unbound(env, bound)
    for entry in stray:
        lines.append(f"  no binding: pid {entry.pid} {entry.name or '(no name)'} ({entry.entrypoint}), session {entry.session_id}")
    blockers += len(stray)
    lines.append(f"PHASE2_GATE_OPEN: from {opens[:10]}, every live Claude process bound at client {floor} or later"
                 if not blockers else f"PHASE2_GATE_CLOSED: {blockers} blocker(s), each named above")
    return not blockers, lines


# ── alive ───────────────────────────────────────────────────────────────────


def judge(env: IdentityEnv, view: Mapping[str, Any]) -> Verdict | None:
    """The holder check for *view*'s holder; a delegated identity's holder is its dispatcher process."""
    holder = view.get("holder")
    if not isinstance(holder, Mapping):
        return None
    if view.get("kind") == "delegated":
        return check_dispatcher(holder, procs=env.procs, host=env.host, identity_dir=env.identity_dir,
                                identity=str(view.get("id")))
    return check_holder(holder, procs=env.procs, host=env.host, identity_dir=env.identity_dir)


def is_alive(env: IdentityEnv, identity_id: str) -> bool:
    """Whether the identity still has a live holder, for the code that reads liveness before it acts (RDR-253 Gap 4:
    worktree removal, tmux cleanup, the restart round). Read only: nothing is recorded, unlike ``nx identity alive``.

    An identity the engine does not know, one that is ended, released or unheld, and a holder the check finds gone are
    not alive. A holder running on this host, and one whose process cannot be judged (a pid that runs but whose start time
    cannot be read), are alive: a reader that cannot prove a holder gone must not act as if it were. A holder on another host
    is alive while its lease is (``state`` live). An engine that cannot be asked raises :class:`IdentityCommandError`."""
    try:
        view = env.client.show(identity_id)
    except IdentityApiError as exc:
        if exc.status == 404:
            return False
        raise IdentityCommandError(f"{exc.code or exc.status}: {exc.message}") from exc
    except IdentityUnavailableError as exc:
        raise IdentityCommandError(f"the engine is not answering ({exc})") from exc
    if view.get("state") not in ("live", "lapsed"):
        return False
    verdict = judge(env, view)
    if verdict is None or verdict.state == GONE:
        return False
    if verdict.state == OTHER_HOST:
        return view.get("state") == "live"
    return True


def alive_lines(env: IdentityEnv, ref: str | None) -> list[str]:
    if ref is None:
        return _sweep_lines(env)
    if ref.isdigit():
        views = _call(bindings_here, env.client, env.host, int(ref), env.identity_dir)
        if not views:
            raise IdentityCommandError(f"no binding for pid {ref} on {describe_host(env.host)}")
    else:
        views = [find(env, ref)]
    lines: list[str] = []
    for view in views:
        verdict = judge(env, view)
        label = f"{view['id']} {_name(view)}"
        if verdict is None:
            lines.append(f"{label}: {view.get('state')}, no process holds it")
            continue
        line = f"{label}: {verdict.state}: {verdict.reason}"
        if verdict.state == GONE:
            try:
                token = _seat_token(env)   # a data credential records gone through its own session's token; a tenant's is None
                answer = env.client.gone(view["id"], int(view["generation"]), holder_process(view["holder"]),
                                         **gone_kwargs(token))
                line += " (recorded)" if answer.get("recorded") else " (already recorded)"
            except IdentityApiError as exc:
                line += f" (not recorded: {with_renew_hint(str(exc.code or exc.status), exc.code)})"
            except IdentityUnavailableError as exc:
                line += f" (not recorded: the engine is not answering: {exc})"
            except IdentityCommandError as exc:
                line += f" (not recorded: {exc})"
        lines.append(line)
    return lines


#: Said when the sweep's ``gone`` is refused with a 403: the credential is the tenant's or the data credential with a
#: live session's token, on an engine after 0.1.208; anything else cannot record a verdict.
_NO_GONE = ("this credential may not record gone verdicts (a data credential needs the live identity token of a session "
            "on the holder's host, and an engine that admits it)")


#: Said when the sweep ends on the calling session's own token: it is stale (the seat has another holder or was let go) or expired.
_STALE_TOKEN = ("this session's own identity token is stale, so no gone verdict was recorded; run it from a live session "
                "that holds its identity")


def _stopped_line(report: Any) -> str:
    return f"checked {report.listed} bindings; {_STALE_TOKEN if report.stale_token else _NO_GONE}"


def _sweep_lines(env: IdentityEnv) -> list[str]:
    facts = env.caller()
    entry = read_registry_entry(facts.claude_pid, env.procs.sessions_dir) if facts.claude_pid > 0 else None
    own = (facts.claude_pid, entry.started_at) if entry is not None else None
    token = _seat_token(env)   # a data credential records gone through its own session's token; a tenant's is None
    report = _call(sweep_host, env.client, env.procs, host=env.host, own=own, identity_dir=env.identity_dir,
                   token=token)
    if report.forbidden:
        return [_stopped_line(report)]
    delegated_gone = _call(sweep_delegated, env.client, env.procs, report.delegated_views, host=env.host, report=report,
                           identity_dir=env.identity_dir, token=token)
    if report.forbidden:
        return [_stopped_line(report)]
    # The token files of holders the engine had already recorded gone, listed or not: the sweep sends nothing for them.
    clean_local_files(env.identity_dir, env.procs, host=env.host, report=report)
    gone = [*report.recorded_gone, *delegated_gone]
    if report.unreachable is not None:   # cleaned up first; then fail, as a sweep with no engine always has
        raise IdentityCommandError(f"the engine is not answering ({report.unreachable}); "
                                   f"{len(gone)} recorded gone before it stopped")
    return [f"{report.listed} bindings on {describe_host(env.host)}: {len(gone)} recorded gone"
            + (f" ({', '.join(gone)})" if gone else "")
            + f", {report.running} running, {report.unknown} not judged, {report.other_host} on other hosts, "
              f"{report.skipped_own} own, {report.skipped_delegated} delegated"
            + (f", {len(report.already_gone)} recorded gone before" if report.already_gone else "")
            + (f", {report.skipped_reserved} inside their 10-minute reservation (run it again after)"
               if report.skipped_reserved else "")
            + (f", {report.skipped_not_lapsed} not lapsed (a leased holder still renewing; run it again after its lease lapses)" if report.skipped_not_lapsed else "")]


# ── release ─────────────────────────────────────────────────────────────────


def _instant(text: object) -> float | None:
    """An engine instant (``2026-11-18T10:00:00Z``) as epoch seconds; None for anything else."""
    if not isinstance(text, str) or not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def release(env: IdentityEnv, ref: str) -> list[str]:
    """Free a seat whose holder is gone (RDR "Take-over", release). No ancestry or interactivity guard: it binds
    nothing, so a person at a plain shell can run it. The tenant credential only: the engine lets a data credential
    release an ephemeral identity with its own token and never a seat, so it is refused here before any call."""
    if getattr(env.client, "scope", None) == SCOPE_DATA:
        raise IdentityCommandError(
            f"a data credential cannot free a seat. Once its holder is gone, `nx identity claim {ref} --take-over` in a "
            "Claude session claims it, and exiting that session frees it; or release with the tenant credential")
    view = find(env, ref)
    name = _name(view)
    if view.get("kind") != "seat":
        raise IdentityCommandError(f"{view['id']} is {view.get('kind')}, not a seat: release frees seats")
    if view.get("state") not in ("live", "lapsed"):
        return [f"{name} is not held ({view.get('state')}); nothing to release"]
    holder = view.get("holder") or {}
    evidence: dict[str, Any] = {"host": env.host}
    if holder_is_local(holder, host=env.host, identity_dir=env.identity_dir):
        verdict = judge(env, view)
        if verdict is None or verdict.state != GONE:
            why = verdict.reason if verdict else "it names no process"
            kind = "is still running" if verdict is not None and verdict.state == RUNNING else "cannot be judged to be gone"
            raise IdentityCommandError(
                f"{name} is held by pid {holder.get('pid')} on this host, which {kind} ({why}). Release frees only a gone "
                f"holder's seat. From an interactive Claude session, 'nx identity claim {name} --take-over' supersedes it.")
        evidence = evidence_body(host=env.host, holder_gone=holder_process(holder))
    else:
        until = _instant(view.get("reserved_until"))
        if view.get("state") == "live" or until is None or env.clock() < until:
            raise IdentityCommandError(
                f"{name} is held by pid {holder.get('pid')} on {describe_host(holder.get('host'))}, whose lease is live"
                + (f" (reserved until {view['reserved_until']})" if view.get("reserved_until") else "")
                + ". Release frees a seat held on another host only after its lapsed lease's 10-minute reservation.")
    _call(env.client.bind, view["id"], "release", int(view["generation"]), evidence)
    return [f"released {name} ({view['id']}): it is unheld and the next launch that names it binds it"]


# ── renew ───────────────────────────────────────────────────────────────────


def renew(env: IdentityEnv) -> list[str]:
    """``renew``: a fresh identity token for the caller's own Claude process, written into its token file. It works
    with the token expired, since the engine knows the holder by host, pid and ``startedAt``. The MCP server does the
    same by itself on its next heartbeat; this is for a person who will not wait, or a session whose server is gone."""
    if (env.environ.get(NX_IDENTITY_TOKEN_ENV) or "").strip():
        raise IdentityCommandError(
            "this process holds a delegated identity (NX_IDENTITY_TOKEN), which lasts only its dispatch: renew gets it no "
            "new token, and the engine does not let a data credential restart a delegated identity. 'nx identity renew' in "
            "the dispatching session renews that session, so the dispatches it makes afterwards get identities")
    claude_pid = env.caller().claude_pid
    facts = CallerFacts(claude_pid=claude_pid, ancestors=())
    entry = _claude_ancestor(env, facts)
    if entry is None:
        raise IdentityCommandError(
            "no Claude session ancestor: renew gets a token for the Claude process it runs under, so run it from inside "
            "that Claude Code session (in the session, '! nx identity renew'); a plain shell has none")
    path = token_path(env.identity_dir, claude_pid, entry.started_at)
    record = read_token_file(path)
    if record is None:
        raise IdentityCommandError(
            f"this Claude process has no identity token file ({path}), so it holds nothing to renew: restart the "
            f"session, or /clear it, to bind one")
    proc_start = record.proc_start or normalise_instant(env.procs.os_start(claude_pid))
    try:
        view = rebind_holder(env.client, record.identity, record.generation, HolderFacts(
            host=record.host or env.host, pid=claude_pid, started_at=entry.started_at, proc_start=proc_start),
            client_version=env.client_version)
    except NotHolder as exc:
        raise IdentityCommandError(
            f"not renewed, and nothing was bound in its place: {_renew_refusal(exc, record.identity)}") from exc
    except IdentityApiError as exc:
        raise IdentityCommandError(f"{exc.code or exc.status}: {exc.message}") from exc
    except IdentityUnavailableError as exc:
        raise IdentityCommandError(f"the engine is not answering ({exc}); nothing was changed, try again when it does") from exc
    if int(view["generation"]) != record.generation:   # an ephemeral released since the read is bound one generation on
        raise IdentityCommandError(
            f"the engine bound {record.identity} at generation {view['generation']}, not at {record.generation} where this "
            f"session holds it (it changed while the call was out): nothing was written, run 'nx identity show'")
    token, lifetime = token_contract.token_from_response(view)
    if token is None:
        raise IdentityCommandError("the engine issued no identity token, so there is none to write")
    expires = token_contract.expires_at(lifetime, now=env.clock())

    def swap(current: TokenFile | None) -> TokenFile | None:
        read = (record.identity, record.generation, record.token)
        if current is None or (current.identity, current.generation, current.token) != read:
            return None   # a SessionStart bind or the MCP server wrote the file while the call was out: theirs stays
        return replace(current, token=token, expires_at=expires, written_at=0.0)

    written = update_token_file(path, swap)
    if written is None or written.token != token:
        raise IdentityCommandError(
            f"{path} changed while renewing (it now names {written.identity if written else 'nothing'}); nothing was "
            f"written, run 'nx identity show'")
    name = f" ({view['name']})" if view.get("name") else ""
    until = datetime.fromtimestamp(expires, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if expires else "unknown"
    return [f"renewed {record.identity}{name} at generation {view['generation']}: the token expires {until}"]


def _renew_refusal(exc: NotHolder, identity: str) -> str:
    """Why ``renew`` bound nothing, and what gets this session an identity again."""
    if exc.code == "binding_changed":   # this process still holds it, so it is the session index that moved
        return (f"another Claude process resumed this session id, so the engine will not bind "
                f"{identity_label(identity, exc.kind, exc.name)} for this session. Run '/clear' in this session to bind it again "
                f"('/resume' of an earlier session of this process does too); resuming this same session id does not")
    advice = ("'/clear' in this session binds it an identity again: the seat its launch names if that is free, else a "
              "new ephemeral one")
    if exc.kind == "seat" and exc.state in _UNHELD_STATES:
        advice += f". Nobody holds the seat, so 'nx identity claim {exc.name} --take-over' takes it back"
    return f"{exc}. {advice}"


# ── claim ───────────────────────────────────────────────────────────────────


def _claude_ancestor(env: IdentityEnv, facts: CallerFacts) -> Any:
    """The registry entry of the caller's nearest Claude ancestor, verified to be a running Claude process: file
    presence alone never decides (RDR "A holder that no longer exists"; a crashed Claude leaves its file behind, and
    ``find_immediate_claude_pid`` falls back to the shell itself). The entry must name this pid's ``startedAt`` and
    ``procStart``, the pid must run with that OS start time (the holder check's registry legs, reused), and its command
    must be ``claude``. None when any of that fails."""
    entry = read_registry_entry(facts.claude_pid, env.procs.sessions_dir) if facts.claude_pid > 0 else None
    if entry is None or entry.started_at is None:
        return None
    verdict = check_holder({"host": env.host, "pid": facts.claude_pid, "started_at": entry.started_at,
                            "proc_start": entry.proc_start}, procs=env.procs, host=env.host)
    if verdict.state == GONE:
        return None
    if env.command_name is not None:
        command = env.command_name(facts.claude_pid).lower()
        if command and not command.startswith("claude"):
            return None
    return entry


#: Seat states with no holder: ``claim`` binds these with ``start`` (RDR-253 Phase 2).
_UNHELD_STATES = frozenset({"unheld", "ended"})


def _held_by(env: IdentityEnv, view: Mapping[str, Any], pid: int, started_at: int, proc_start: str | None) -> bool:
    """Whether the process *pid* itself holds *view*: the holder's pid and both start times are its own."""
    holder = view.get("holder") or {}
    return (view.get("state") in ("live", "lapsed") and holder.get("pid") == pid and holder.get("started_at") == started_at
            and holder.get("proc_start") in (None, proc_start)
            and holder_is_local(holder, host=env.host, identity_dir=env.identity_dir, process=(pid, started_at)))


def claim(env: IdentityEnv, ref: str) -> list[str]:
    """``claim <seat> --take-over``: supersede the seat's holder with the caller's own Claude process.

    A seat nobody holds (``unheld`` or ``ended``) is bound with ``start``, which every credential may send: a running
    session on a data-scoped credential (a Claude Desktop session, kestrel 2026-11-22) can claim a seat made for it
    without a new SessionStart. So is a held seat that the engine takes a ``start`` of (nexus-86omu: after a power
    outage): its holder is gone (the engine recorded it, or the holder check here finds it so; the holder is then named as
    ``holder_gone`` evidence, as the SessionStart bind sends it), or lapsed on another host past its reservation, or is
    the caller's own process. Any other held seat is taken over with ``takeover``, a tenant-credential event; if the seat
    moved between the read and a ``start``, the claim reads it again once."""
    facts = env.caller()
    entry = _claude_ancestor(env, facts)
    if entry is None:
        raise IdentityCommandError(
            "no Claude session ancestor: take-over binds the Claude process it runs under, so run it from inside an "
            "interactive Claude Code session (a plain shell has none, and a registry file left by a Claude that has "
            "exited, or by a pid since reused, is not one)")
    if entry.entrypoint not in INTERACTIVE_ENTRYPOINTS:
        raise IdentityCommandError(
            f"take-over runs only from an interactive Claude session (entrypoint cli or claude-desktop); this Claude "
            f"process has entrypoint {entry.entrypoint!r} (a claude -p child is sdk-cli)")
    proc_start = normalise_instant(env.procs.os_start(facts.claude_pid))
    evidence = evidence_body(
        session_id=entry.session_id, host=env.host, pid=facts.claude_pid, started_at=entry.started_at,
        proc_start=proc_start, pane=(env.environ.get("TMUX_PANE") or "").strip() or entry.tmux,
        client_version=env.client_version, lease="unleased" if entry.desktop else "leased")
    for attempt in (1, 2):
        view = find(env, ref)
        name = _name(view)
        if view.get("kind") != "seat":
            raise IdentityCommandError(f"{view['id']} is {view.get('kind')}, not a seat: only a seat is claimed")
        holder = view.get("holder") or {}
        holder_pid = holder.get("pid")
        if (view.get("state") in ("live", "lapsed") and holder_is_local(holder, host=env.host, identity_dir=env.identity_dir)
                and holder_pid != facts.claude_pid and holder_pid in facts.ancestors):
            raise IdentityCommandError(
                f"{name} is held by pid {holder_pid}, an ancestor of this process: a child cannot take its parent's seat")
        previous = _previous(env, facts.claude_pid, entry.started_at)
        gone_holder = None
        if view.get("state") in ("live", "lapsed"):
            verdict = judge(env, view)
            if view.get("gone_at") or (verdict is not None and verdict.state == GONE):
                gone_holder = holder_process(holder)
        own = _held_by(env, view, facts.claude_pid, entry.started_at, proc_start)
        free = (view.get("state") in _UNHELD_STATES or gone_holder is not None or own
                or reservation_over(view, host=env.host, identity_dir=env.identity_dir))
        event = "start" if free else "takeover"
        body = {**evidence, "holder_gone": gone_holder} if gone_holder is not None else evidence
        if own:
            body = {**body, "host": holder["host"]}   # the engine reads the same process by the holder row's own host name
        try:
            bound = env.client.bind(view["id"], event, int(view["generation"]), body)
        except IdentityApiError as exc:
            if exc.status == 409 and attempt == 1 and (exc.code == "generation_conflict"
                                                        or (event == "start" and exc.code in ("held", "holder_mismatch"))):
                continue  # the seat moved between the read and the bind: read it again, once (as the hook's bind does)
            raise IdentityCommandError(engine_said(exc)) from exc
        except IdentityUnavailableError as exc:
            raise IdentityCommandError(f"the engine is not answering ({exc})") from exc
        break
    token, lifetime = token_contract.token_from_response(bound)
    _write_token(env, bound, token, lifetime, entry, proc_start, host=body["host"])
    verb = "claimed" if event == "start" else "took over"
    lines = [f"{verb} {name} ({view['id']}) at generation {bound['generation']}: pid {facts.claude_pid} holds it now"]
    if previous is not None and previous["id"] != view["id"]:
        lines.append(_close_previous(env, previous, evidence))
    return lines


def _previous(env: IdentityEnv, claude_pid: int, started_at: int) -> dict[str, Any] | None:
    for view in _call(bindings_here, env.client, env.host, claude_pid, env.identity_dir):
        holder = view.get("holder") or {}
        if view.get("kind") != "delegated" and holder.get("pid") == claude_pid and holder.get("started_at") == started_at:
            return dict(view)
    return None


def _close_previous(env: IdentityEnv, previous: Mapping[str, Any], evidence: Mapping[str, Any]) -> str:
    """An ephemeral identity the caller held ends; a seat it held is released and left unheld."""
    event = "end" if previous.get("kind") == "ephemeral" else "release"
    body = dict(evidence)
    prev_holder = previous.get("holder") or {}
    if holder_is_local(prev_holder, host=env.host, identity_dir=env.identity_dir,
                       process=(evidence.get("pid"), evidence.get("started_at"))):
        body["host"] = prev_holder["host"]   # a self-release names the holder row's own host, which may predate the stable host key
    try:
        env.client.bind(previous["id"], event, int(previous["generation"]), body if event == "release" else None)
    except IdentityApiError as exc:
        return f"note: the caller's previous identity {previous['id']} was not closed ({exc.code or exc.status}: {exc.message})"
    return f"closed the previous identity {previous['id']} ({event})"


def _write_token(env: IdentityEnv, bound: Mapping[str, Any], token: str | None, lifetime: float | None, entry: Any,
                 proc_start: str | None, *, host: str) -> None:
    """The caller's process token file, from the take-over's answer. The MCP server re-reads it on its heartbeat and
    adopts the new identity (RDR "Handover to the MCP server"). Session ids accumulate under one identity only. *host*
    is the one the bind named, which the holder row now carries and which a refresh or fork from this file must repeat."""
    path = token_path(env.identity_dir, entry.pid, entry.started_at)

    def record(current: TokenFile | None) -> TokenFile:
        earlier = current.session_ids if current is not None and current.identity == bound["id"] else ()
        ids = earlier + ((entry.session_id,) if entry.session_id and entry.session_id not in earlier else ())
        return TokenFile(identity=bound["id"], generation=int(bound["generation"]), token=token,
                         expires_at=token_contract.expires_at(lifetime, now=env.clock()), session_id=entry.session_id,
                         pid=entry.pid, started_at=entry.started_at, proc_start=proc_start, host=host,
                         registry_dir=str(env.procs.sessions_dir), session_ids=ids)

    update_token_file(path, record)
