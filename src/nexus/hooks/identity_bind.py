# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The SessionStart hook's identity leg (RDR-253 Step 3, nexus-hczdo.1.4).

:func:`bind_at_session_start` gathers what the process knows about itself (its Claude pid, OS start time, registry
file, launch name), applies the policy table (:class:`nexus.identity.binder.SessionBinder`), and returns what the hook
should say, what the T1 handoff marker should carry and what the detached host sweep needs
(:mod:`nexus.hooks.identity_sweep_child`; the hook itself sends no sweep request, nexus-fban1). It never
raises: a SessionStart hook must not fail a session over identity, so an engine that cannot be reached, or a bug
here, becomes one line saying the session is unbound.

Called from :func:`nexus.hooks.session_start` as a call site only; the logic lives in :mod:`nexus.identity`.
Imported lazily by its caller: a hook pays its import cost on every invocation.

Not bound here, by design:

* a process with ``NX_IDENTITY_BIND=0`` in its environment (a harness or automation that carries an engine credential
  it must not bind an identity with): it binds nothing and makes no engine call;
* a process that carries ``NX_IDENTITY_TOKEN`` (a delegated child): the dispatcher bound it;
* a process that inherited ``NX_SESSION_ID`` (a nested subprocess reusing its parent's session): the session id is
  not this process's, and binding it would re-point the parent's id at the child (the same rule that keeps the
  ``current_session`` file alone);
* a process with no Claude ancestor (``nx hook session-start`` typed in a shell).

On Windows the start time is the process creation time (:mod:`nexus.identity.holder`), so the holder check, the
pending file and the in-place ``/restart`` rebind work there as on POSIX.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nexus.hooks.identity_sweep_child import SweepRequest
from nexus.identity.binder import HANDOFF_SOURCES, NX_SEAT_ENV, BindOutcome, LaunchFacts, SessionBinder
from nexus.identity.holder import CommandLine, Processes, epoch_seconds, this_host

#: ``NX_IDENTITY_BIND=0`` makes the hook bind nothing and make no engine call (the MCP server's lease has its own
#: switch, ``NX_IDENTITY_LEASE=0``).
NX_IDENTITY_BIND_ENV = "NX_IDENTITY_BIND"

#: What the hook says when the Claude registry file never appeared (the MCP server then binds from the pending file).
_PENDING_NOTICE = ("identity: not bound yet. The Claude registry file did not appear within 5 seconds; "
                   "the MCP server will bind this session when it does.")

#: What the hook adds when it bound nothing and left a pending file (another binder of this process held the creation
#: lock, or the engine could not be used).
_LATER_PENDING_NOTICE = "identity: the MCP server binds this session on a later heartbeat"
#: What it adds when another binder held the creation lock and there is nothing to leave.
_LOCKED_UNBOUND_NOTICE = ("identity: nothing is left for the MCP server to bind from ({why}), so this session stays "
                          "unbound unless that other process binds it")

#: What the hook says when it could not read how Claude was launched and no NX_SEAT names the seat.
_UNREAD_LAUNCH_NOTICE = ("identity: this process's command line could not be read, so a seat named with -n, if there is "
                         "one, was not seen; NX_SEAT claims a seat without it")


@dataclass
class IdentityResult:
    outcome: BindOutcome | None = None
    notices: list[str] = field(default_factory=list)
    #: what the host sweep needs, when the bind calls for one; the hook starts the sweep detached after its markers
    sweep_request: SweepRequest | None = None
    #: why this start left the session without an identity, for the mailbox line ("" where it has one, or nothing says)
    unbound_why: str = ""
    #: what can bind it later: ``server`` (a pending file is written and the MCP server's lease binds from it),
    #: ``other`` (the process that holds the creation lock), ``start`` (the next SessionStart tries again), ``never``, or
    #: ``adds`` (the MCP server adds this session to ``held_identity`` once the engine answers)
    bind_later: str = "start"
    #: the identity this process's token file still names when the engine could not be used to bind this start, or ""
    held_identity: str = ""

    def unbound(self, why: str, later: str = "start") -> None:
        self.unbound_why, self.bind_later = why, later

    def text(self) -> str:
        return "\n".join(self.notices)


def launch_name_from_args(line: CommandLine) -> str | None:
    """The ``-n`` / ``--name`` value among the arguments of a Claude Code launch, or None.

    In the exact arguments a prompt is one element, so its words are never read as options; ``--`` ends the options.
    Claude Code takes an option after a prompt (measured, 2.1.358), so a positional does not end the search there. A
    line split at spaces cannot tell a prompt from options: the search then ends at the first word that is not an
    option, which also misses a ``-n`` written after another option's value."""
    tokens = line.argv[1:]
    for i, token in enumerate(tokens):
        if token == "--":
            break
        if token in ("-n", "--name"):
            return (tokens[i + 1] or None) if i + 1 < len(tokens) else None
        if token.startswith("--name="):
            return token.split("=", 1)[1] or None
        if not line.exact and not token.startswith("-"):
            break
    return None


def launch_name_of(procs: Processes | Any, pid: int) -> tuple[str | None, bool]:
    """``(the -n name the Claude process *pid* was launched with, or None; whether its arguments could be read)``. A
    read that fails is logged: a ``-n`` launch then claims no seat."""
    line = procs.command_line(pid)
    if line is None:
        _log().warning("identity_launch_command_line_unreadable", claude_pid=pid,
                       consequence="a seat named with -n is not claimed; NX_SEAT claims a seat without this read")
        return None, False
    return launch_name_from_args(line), True


def bind_at_session_start(
    session_id: str, source: str | None, *, env: Mapping[str, str] | None = None, claude_pid: int | None = None,
    procs: Processes | Any | None = None, client: Any = None, config_dir: Path | None = None,
    clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
) -> IdentityResult:
    """Run the identity leg of SessionStart. Every argument after *source* is an injection seam for the tests; the
    hook passes none of them."""
    result = IdentityResult()
    try:
        _run(result, session_id, source or "", env if env is not None else os.environ, claude_pid, procs, client,
             config_dir, clock, sleep)
    except Exception as exc:  # noqa: BLE001 — a hook must never fail a session over identity
        _log().warning("identity_bind_failed", error=f"{type(exc).__name__}: {exc}")
        result.notices.append("identity: not bound (the identity step failed; see the nx log)")
        if not result.unbound_why:
            result.unbound("the identity step failed (see the nx log)")
    return result


def _log():
    import structlog  # noqa: PLC0415 — deferred: hook import cost

    return structlog.get_logger("nexus.hooks.identity_bind")


def _run(result: IdentityResult, session_id: str, source: str, env: Mapping[str, str], claude_pid: int | None,
         procs: Processes | Any | None, client: Any, config_dir: Path | None, clock: Callable[[], float],
         sleep: Callable[[float], None]) -> None:
    # The client switch: a harness or automation that holds an engine credential it must not bind an identity with
    # sets NX_IDENTITY_BIND=0. Checked before anything reads the machine or builds a client.
    if (env.get(NX_IDENTITY_BIND_ENV) or "").strip() == "0":
        result.notices.append(f"identity: {NX_IDENTITY_BIND_ENV}=0, so this session binds nothing")
        result.unbound(f"{NX_IDENTITY_BIND_ENV}=0 is set", "never")
        return
    from nexus.identity.bind_client import IdentityClient, IdentityUnavailableError  # noqa: PLC0415
    from nexus.identity.token_file import identity_dir  # noqa: PLC0415

    if (env.get("NX_IDENTITY_TOKEN") or "").strip():
        result.unbound("it was handed another session's identity token (a delegated child)", "never")
        return
    if (env.get("NX_SESSION_ID") or "").strip():
        result.notices.append("identity: this process inherited NX_SESSION_ID (a nested subprocess), so it binds nothing")
        result.unbound("it inherited NX_SESSION_ID (a nested subprocess)", "never")
        return
    if claude_pid is None:
        from nexus.session import _command_name_of, find_immediate_claude_pid  # noqa: PLC0415

        claude_pid = find_immediate_claude_pid()
        if claude_pid <= 0 or not _command_name_of(claude_pid).lower().startswith("claude"):
            result.unbound("no Claude process was found above the hook")
            return
    if config_dir is None:
        from nexus import config as _nx_config  # noqa: PLC0415 — a module attribute so a patched config dir reaches it

        config_dir = _nx_config.nexus_config_dir()
    procs = procs if procs is not None else Processes()
    host = this_host() if getattr(procs, "host", None) is None else procs.host
    directory = identity_dir(config_dir)
    from nexus.identity.holder import normalise_instant  # noqa: PLC0415

    proc_start = normalise_instant(procs.os_start(claude_pid))
    try:
        # importlib.metadata, not nexus.db.client_identity: importing nexus.db runs its package init
        # on every hook call (tests/test_z0o2p24_client_version_header.py).
        from importlib.metadata import version as _dist_version  # noqa: PLC0415

        version = _dist_version("conexus")
    except Exception:  # noqa: BLE001
        version = None
    facts = LaunchFacts(source=source, session_id=session_id, host=host, claude_pid=claude_pid, proc_start=proc_start,
                        client_version=version, seat=(env.get(NX_SEAT_ENV) or "").strip() or None,
                        pane=(env.get("TMUX_PANE") or "").strip() or None)
    try:
        engine = client if client is not None else IdentityClient.from_config(timeout=5.0)
    except IdentityUnavailableError as exc:
        result.notices.append(f"identity: not bound, no engine to bind against ({exc})")
        result.unbound("there is no engine to bind against")
        _note_held(result, directory, procs, claude_pid, proc_start, source, env)
        if (source != "compact" and not result.held_identity and _server_cannot(proc_start, env) is None
                and _engine_configured(config_dir, env)):
            _read_launch_name(result, facts, procs, claude_pid)
            _leave_to_the_server(result, directory, facts)
            result.notices.append(_LATER_PENDING_NOTICE)
        return
    try:
        _bind(result, engine, facts, source, env, procs, directory, host, claude_pid, proc_start, session_id, clock, sleep)
    finally:
        if client is None:
            engine.close()


def _engine_configured(config_dir: Path, env: Mapping[str, str]) -> bool:
    """Whether anything on this machine names an engine: a URL, a host, a mint credential or a local cluster. With none
    there is nothing a later heartbeat could bind to, so no pending file is left and none is promised. A static token
    alone names no engine, and no stored credential is read here (nexus-ec37o)."""
    try:
        from nexus.config import get_service_url  # noqa: PLC0415 — only an unbound start
        from nexus.db.pg_provision import CREDENTIALS_FILENAME  # noqa: PLC0415 — as above
        from nexus.db.service_endpoint import mint_armed  # noqa: PLC0415 — as above

        return bool(get_service_url() or env.get("NX_SERVICE_HOST") or env.get("NX_SERVICE_PORT") or mint_armed()
                    or (config_dir / CREDENTIALS_FILENAME).exists())
    except Exception:  # noqa: BLE001 — a setting that cannot even be read is still a setting
        return True


def _note_held(result: IdentityResult, directory: Path, procs: Processes | Any, claude_pid: int, proc_start: str | None,
               source: str, env: Mapping[str, str]) -> None:
    """The engine could not be used, but an earlier start of this process may have left it an identity: its token file
    names it, and the MCP server's lease goes on holding it. After a ``/clear`` that lease adds the new session to it
    (the fork row) once the engine answers, unless the lease is off."""
    from nexus.identity.token_file import ancestor_token_path, read_token_file  # noqa: PLC0415 — only an unbound start

    path = ancestor_token_path(directory, claude_pid, procs.sessions_dir)
    record = read_token_file(path) if path is not None else None
    if record is None or (record.proc_start and proc_start and record.proc_start != proc_start):
        return   # none, or an earlier owner of the pid left it with its registry file
    result.held_identity = record.identity
    if source in ("clear", "fork") and env.get("NX_IDENTITY_LEASE") != "0":
        result.bind_later = "adds"


def _server_cannot(proc_start: str | None, env: Mapping[str, str]) -> str | None:
    """Why the MCP server cannot bind this session from a pending file, or None when it can."""
    if proc_start is None:
        return "the process start time cannot be read"
    return "NX_IDENTITY_LEASE=0 is set" if env.get("NX_IDENTITY_LEASE") == "0" else None


def _read_launch_name(result: IdentityResult, facts: LaunchFacts, procs: Processes | Any, claude_pid: int) -> None:
    # NX_SEAT and this launch name are all that claim a seat; the registry's name, /rename included, only titles.
    facts.name, read = launch_name_of(procs, claude_pid)
    if not read and facts.seat is None:
        result.notices.append(_UNREAD_LAUNCH_NOTICE)


def _leave_to_the_server(result: IdentityResult, directory: Path, facts: LaunchFacts) -> None:
    """The pending file the MCP server binds this session from, on a heartbeat."""
    from nexus.identity.pending import Pending, write_pending  # noqa: PLC0415

    write_pending(directory, Pending(session_id=facts.session_id, source=facts.source, seat=facts.seat, name=facts.name,
                                     os_start=facts.proc_start, claude_pid=facts.claude_pid, pane=facts.pane),
                  epoch_seconds(facts.proc_start))
    result.bind_later = "server"   # only once the file is there


def _bind(result: IdentityResult, engine: Any, facts: LaunchFacts, source: str, env: Mapping[str, str],
          procs: Processes | Any, directory: Path, host: str, claude_pid: int, proc_start: str | None,
          session_id: str, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    from nexus.identity.bind_client import SCOPE_DATA  # noqa: PLC0415
    from nexus.identity.sweep import clean_local_files  # noqa: PLC0415
    from nexus.identity.token_file import token_path  # noqa: PLC0415

    binder = SessionBinder(client=engine, procs=procs, identity_dir=directory, clock=clock, sleep=sleep)

    server_cannot = _server_cannot(proc_start, env)
    nothing_left = "" if server_cannot is None else f", and {server_cannot}"
    if source != "compact":
        _read_launch_name(result, facts, procs, claude_pid)
    if source != "compact" and not binder.await_registry(facts):
        result.unbound(f"the Claude registry file did not appear{nothing_left}")
        if server_cannot is None:
            _leave_to_the_server(result, directory, facts)
            result.notices.append(_PENDING_NOTICE)
        else:
            result.notices.append(f"identity: not bound; the Claude registry file did not appear and {server_cannot}")
        clean_local_files(directory, procs, host=host)
        return
    if source == "compact":
        from nexus.identity.holder import read_registry_entry  # noqa: PLC0415

        entry = read_registry_entry(claude_pid, procs.sessions_dir)
        if entry is not None:
            facts.with_registry(entry)

    outcome = binder.bind(facts, env=env)
    result.outcome = outcome
    result.notices.extend(outcome.notices)
    if outcome.row == "create_locked":
        result.unbound(f"another process of this session is still making its identity{nothing_left}", "other")
        if server_cannot is None:
            _leave_to_the_server(result, directory, facts)
            result.notices.append(_LATER_PENDING_NOTICE)
        else:
            result.notices.append(_LOCKED_UNBOUND_NOTICE.format(why=server_cannot))
    if outcome.action in ("unbound",):
        if outcome.row == "engine_unavailable":
            result.unbound("the engine is not answering")
            _note_held(result, directory, procs, claude_pid, proc_start, source, env)
            if not result.held_identity and server_cannot is None:
                _leave_to_the_server(result, directory, facts)
                result.notices.append(_LATER_PENDING_NOTICE)
        elif outcome.row == "engine_refused":
            result.unbound("the engine refused the bind")
        return

    token_file = outcome.token_file
    if token_file is None and facts.started_at is not None:   # a compaction binds nothing; the session's file is still there
        own = token_path(directory, claude_pid, facts.started_at)
        token_file = own if own.exists() else None
    if token_file is None and getattr(engine, "scope", None) == SCOPE_DATA:
        _log().info("identity_sweep_not_requested", reason="no token file for a data credential", claude_pid=claude_pid)
        return
    result.sweep_request = SweepRequest(identity_dir=directory, claude_pid=claude_pid, started_at=facts.started_at,
                                        token_file=token_file)


def handoff_fields(result: IdentityResult, source: str | None) -> dict[str, Any]:
    """The extra fields the T1 handoff marker carries for *result*: identity, generation and the token file's
    path, on ``clear``, ``resume`` and ``fork`` when the hook bound or kept an identity; else nothing."""
    outcome = result.outcome
    if source not in HANDOFF_SOURCES or outcome is None or not outcome.handoff:
        return {}
    return {"identity": outcome.identity, "generation": outcome.generation, "token_file": str(outcome.token_file)}
