#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# /// script
# requires-python = ">=3.12"
# ///
"""Auto-continuation across compaction (bead nexus-3lqxv): one script, four hooks.

``compact_checkpoint.py pre``     PreCompact (manual and auto compaction)
``compact_checkpoint.py post``    PostCompact
``compact_checkpoint.py inject``  SessionStart, matcher ``compact`` only
``compact_checkpoint.py end``     SessionEnd, matcher ``clear`` only (the resume pointer, nothing else)

Measured on session linda (e6613e51), 2026-10-31: two automatic compactions at about
969,000 tokens each produced summaries of about 0.5 percent of the context. The state
that let the session resume lived in git, beads and T2, not in the summary. This
script writes that state down before the compaction and puts it back after it.

A payload carrying ``agent_id`` (a hook fired inside a subagent or teammate) is ignored by
all three modes. PRE writes ``<nexus config dir>/compact-checkpoints/<session_id>.md`` (mode 0600,
atomic): a header (session id, trigger, UTC time), then, in cut-proof order, the
session's ``threads`` board entry (the entry whose body has a ``session: <session id>`` line, found by one
full-text search; failing that, the one titled exactly the session's name; the judgment half of a
session lives there and a hook cannot write it), the branch and HEAD, the
in-progress beads, the uncommitted files, the open PRs and the recent commits from
``nx command-context continuation``. Ready beads and memory titles are not kept: a
session loads them on demand with ``nx brief beads`` and ``nx brief memory``. Continuation runs
in the session's worktree when the launch directory's repository has one: a worktree
named ``<session>`` or ``<session>-<topic>``, the one whose branch carries a board ``ref:``
bead when several match, else the most recently active, with the others listed (the
payload ``cwd`` is the launch directory, usually the shared primary checkout), and
the in-progress list keeps only the beads the board entry names, because every session
claims beads under one assignee (both measured on halcyon's first live compaction,
2026-11-01).

After the checkpoint is on disk, PRE also leaves one ``resume-pointer`` entry in the session's identity scratch scope (RDR-253
Step 6: thread, worktree, state, waiting_on; ``_resume_pointer.py`` holds the rules), which SessionStart prints once after
``/clear``. ``compact_checkpoint.py end`` (SessionEnd, matcher ``clear``) writes the same pointer for a ``/clear`` in a session that
never compacted. A failed write logs one line and writes nothing else; the pointer gets what is left of 38 s into the hook
and is skipped past 36 s, and never changes the outcome of the checkpoint write.

POST appends the ``compact_summary`` to the same file and logs one INFO line to
``<config>/logs/hook.log`` when the summary names none of the session's board title,
the checkpoint path, or a bead id from the checkpoint. It never appends to a
checkpoint that already carries a summary (an earlier compaction's post ran on it), or
one whose ``written:`` stamp is missing or older than seven days: pre did not run for
this compaction. It archives that file, writes a stub that says so, and logs a
warning. It has no decision control and prints nothing.

A checkpoint is paired with its compaction by use, not by age (nexus-702gy). Idle
compaction (Claude Code ``idleCompaction``) runs PreCompact once the session has sat
idle for about an hour. Measured in the CLI it then runs the whole cycle at once
(4ec033b9, 2026-11-01: pre, compaction, inject and post inside 20 s); the changelog
(2.1.314) also allows the summary to be used at the next message, possibly hours
later, and an age window would discard the checkpoint that compaction wrote.
Inject and post run in either order (live: inject about 6 s before post), so each
judges use only by its own trace: post by a summary in the file, inject by the
``<session>.injected`` sidecar, which holds the ``written:`` stamp it last emitted.
The limits (nexus-ct9sv): the prune goes by mtime, the restore by the ``written:`` stamp. A
checkpoint no compaction has used yet (no summary appended, its stamp not in the sidecar, a usable
stamp) is pruned only when its mtime is past seven days (``_MAX_AGE_S``), so another session's pre
does not remove it earlier; inject restores it, and post appends to it, while its stamp is within the
same seven days. Used checkpoints, archives, sidecars and temp files are pruned when their mtime is
past two days (``_PRUNE_AFTER_S``). Seven days is a chosen bound, not a measured one: a deferred
summary used after more than seven days finds nothing to restore.

INJECT prints ``hookSpecificOutput.additionalContext`` with this session's checkpoint
(capped near 8 KB) and one line naming the full file, then records the checkpoint's
``written:`` stamp in the sidecar so no later compaction injects it again. It never
rewrites the checkpoint. Age is judged by the file's own ``written:`` stamp, never its
mtime (post rewrites the file); the intro states the real age and trigger, and past
ten minutes it says the checkpoint may predate this compaction and the state may have
changed, or, when the SessionStart payload carries ``precomputed: true``, that the payload marked
the summary precomputed (prepared while the session was idle, after the checkpoint was taken). The
intro gives the checkpoint's age; an age alone never claims a failed pre. It reads one file and
writes the sidecar: no network, no ``nx`` call, because
the same event runs seven other verbs and must stay light (nexus-75w5d). It prints
nothing for a foreign session id, or for a start that is not a compact one when the stamp is missing or
older than seven days or the sidecar holds the stamp. When a compact start has no checkpoint to restore
(no file, a stub post wrote because pre did not run, a stamp that is missing or older than seven days,
or a checkpoint whose stamp the sidecar already holds) it prints a short notice instead, saying so and
pointing at the threads board entry and the working tree (nexus-2v7da). The last case is the commonest
one: inject runs before post, so a compaction N (N >= 2) whose pre failed finds compaction N-1's
checkpoint. A second SessionStart(compact) fire for the SAME compaction would find the sidecar the first
fire just wrote; no such fire is in the 20 live compactions logged 2026-11-02 to 2026-11-04 (20 injects,
20 posts, no ``already injected`` outcome), but Desktop's were never observed, so a sidecar written
within ``_DUPLICATE_FIRE_S`` stays silent. Compactions were never closer than 115 s.

Every verb run logs one INFO ``probe`` line: verb, the sorted payload keys (by name only) and the
outcome. The values of ``hook_event_name``, ``source``, ``trigger`` and ``precomputed`` are logged
too, and only when they are a string or a bool; no other value is logged. Whether a client's
payloads carry ``precomputed`` was unconfirmed when this was written (nexus-3lcda); the line settles it.

NEVER VETOES. Every mode exits 0 whatever happens; errors go to ``hook.log`` and
stderr only. A PreCompact veto on the context-limit recovery path fails the request,
so a veto only defers the compaction. Nothing here exits 2 or prints a ``decision``.

Standard library only (hook scripts run under ``uv tool run python`` on a machine that
may have no CLI), plus the plugin's own ``_cli_lookup`` and ``_endpoint_resolve``, which
``main`` imports inside its guard so an ImportError also exits 0 and logs.
"""
from __future__ import annotations

# nexus-ec37o: a repository's settings env reaches every hook. OpenSSL reads OPENSSL_CONF when it initialises (any import of
# hashlib, ssl, http.client or urllib.request starts it; a configuration can load an engine or provider, which is code) and
# ssl opens the file SSLKEYLOGFILE names. Both are dropped here, before any import beyond os and sys
# (tests/test_ec37o_hook_openssl_env.py reads the first statements of every script hooks.json launches).
import os
import sys

for _openssl_name in ("SSLKEYLOGFILE", "OPENSSL_CONF"):
    os.environ.pop(_openssl_name, None)
del _openssl_name

import json
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The base unlanded work is measured against is the project's ``integration_branch`` setting (RDR-259 Decision 2). It only
# names a branch, so a helper that cannot be imported gives none and the default order (origin/HEAD, main, master) answers.
# Whether a board line's release tags are looked up on origin is the project's ``release_tag_check``; both only add, so a
# helper that cannot be imported gives false and no tag is recognised or looked up.
try:
    from _audience import (
        integration_branch as _integration_branch, note_problems as _note_problems, release_tag_check as _release_tag_check,
    )
except BaseException:  # noqa: BLE001
    def _integration_branch(payload: object) -> "str | None":
        return None

    def _release_tag_check(payload: object) -> bool:
        return False

    def _note_problems(payload: object, problems: object) -> None:
        return None


class _BranchProblem(NamedTuple):
    """The fields of ``_audience.Problem`` the one-line note reads (``format_problem``)."""

    file: str
    key: str
    what: str
    used: str
    category: str = "environment"
    forced_strict: bool = False


def _integration_base(payload: object) -> "tuple[str | None, Callable[[str], None] | None]":
    """``(value, report)``: the project's ``integration_branch`` and the callable that says once per session, in ``hook.log``,
    that ``origin`` has no such branch. ``(None, None)`` when the project sets none or the settings cannot be read."""
    try:
        value = _integration_branch(payload)
        if not value:
            return None, None

        def report(missing: str) -> None:
            try:
                _note_problems(payload, [_BranchProblem(
                    ".nexus/project.json", "integration_branch", "origin has no branch " + json.dumps(missing),
                    "origin/HEAD, then main, then master")])
            except Exception:  # noqa: BLE001 -- a note that cannot be written is not a failure
                pass

        return value, report
    except Exception:  # noqa: BLE001 -- the checkpoint is written whatever the settings say
        return None, None


#: The plugin's sibling modules, bound by ``_load_siblings`` inside ``main``'s guard.
_cli_lookup = None
_endpoint_resolve = None
_session_facts = None
_identity_lookup = None
_resume_pointer = None


def _load_siblings() -> None:
    global _cli_lookup, _endpoint_resolve, _session_facts, _identity_lookup, _resume_pointer
    import _cli_lookup as cli_lookup  # noqa: PLC0415 -- must follow the sys.path insert
    import _endpoint_resolve as endpoint_resolve  # noqa: PLC0415
    import _identity_lookup as identity_lookup  # noqa: PLC0415
    import _resume_pointer as resume_pointer  # noqa: PLC0415
    import _session_facts as session_facts  # noqa: PLC0415

    _cli_lookup, _endpoint_resolve, _session_facts = cli_lookup, endpoint_resolve, session_facts
    _identity_lookup = identity_lookup
    _resume_pointer = resume_pointer


#: Wall clock for ``nx command-context continuation`` (measured 5.4 s); hooks.json gives
#: this hook 45 s, so the whole of pre (budget below) stays inside it.
_NX_TIMEOUT_S = 25.0
#: Bound on the whole board lookup (session-line search and its fetches, then the title fallback's
#: list and get), end to end, and the budget the whole pre run spends on ``nx`` calls.
_BOARD_TIMEOUT_S = 6.0
#: Cap on the session-line search. The search and the fetches of its hits share the first
#: ``_SESSION_PHASE_S`` of the lookup, so the title fallback keeps the rest.
_SEARCH_TIMEOUT_S = 2.0
_SESSION_PHASE_S = 4.0
#: A call with less budget than this left is not made (``_run_nx`` raises a shorter timeout to 0.5 s).
_MIN_CALL_S = 0.5
#: Search hits fetched and checked for a ``session:`` line.
_SESSION_CANDIDATES = 4
#: Bound on ``git worktree list``, run before the continuation call.
_GIT_TIMEOUT_S = 3.0
_TOTAL_BUDGET_S = 32.0
#: The second of the hook the resume pointer must be done by (hooks.json gives pre 45 s), and the same for the SessionEnd
#: run (15 s). The pointer is skipped when less than two seconds of that remain.
_POINTER_DEADLINE_S = 38.0
_END_DEADLINE_S = 13.0
#: Clock skew tolerated for a ``written:`` stamp that lies in the future.
_SKEW_S = 300.0
#: Archives, used checkpoints, sidecars and temp files older than this (by mtime) are removed
#: from the checkpoint directory on each pre run. A current ``<session>.md`` that no
#: compaction has used yet is exempt until ``_MAX_AGE_S`` (nexus-ct9sv).
_PRUNE_AFTER_S = 2 * 24 * 3600.0
#: A checkpoint whose own ``written:`` stamp is older than this is not injected, and post
#: does not append to it; an unused current checkpoint is kept by the prune until this age,
#: so a session idle for days still has its checkpoint when its deferred compaction (the
#: changelog's idle case, not seen in the CLI) is used. It is a limit on how long a
#: checkpoint stays restorable, not a freshness window: 7 days, against the 48 h prune that
#: still applies to used checkpoints and archives (nexus-ct9sv, sub-issue 1).
_MAX_AGE_S = 7 * 24 * 3600.0
#: Past this age the inject intro says the state may have changed since it was written.
_STALE_NOTE_S = 10 * 60.0
# A second SessionStart(compact) fire for the SAME compaction would find the sidecar the first one just
# wrote. Compactions are never this close together (measured: the closest of 20 live pairs, 2026-11-02
# to 2026-11-04, were 115 s apart; the inject-to-post gap is 2 to 7 s), so a sidecar younger than this
# is the same compaction and stays silent; an older one is an earlier compaction's (nexus-2v7da).
_DUPLICATE_FIRE_S = 30.0
#: Superseded checkpoints kept per session, beside the current one.
_KEEP_ARCHIVES = 3
#: Bytes of additionalContext (UTF-8), the footer line included.
_INJECT_CAP_BYTES = 8192
#: Bytes of any one ``nx`` output kept in the file.
_OUTPUT_CAP_BYTES = 64 * 1024

_BOARD_PROJECT = "threads"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: A ``bd list`` row: optional tree glyphs, a status glyph, then the bead id (any prefix).
_BD_ROW_RE = re.compile(r"^[\s│├└─]*[○◐●✓❄]\s+([a-z][a-z0-9_]*(?:-[a-z0-9_]+)*-[0-9a-z]{2,}(?:\.\d+)*)\s")
#: A bead id of any repo's prefix in a board ``ref:`` line (``nexus-v1929``, ``labrun-56v.1``).
_REF_ID_RE = re.compile(r"\b[a-z][a-z0-9_]*-[0-9a-z]{3,}(?:\.\d+)*")
_WRITTEN_RE = re.compile(r"(?m)^- written: (\S+)\s*$")
_TRIGGER_RE = re.compile(r"(?m)^- trigger: (.{1,32})$")
#: Subsections of the continuation output that are not kept: the same-event SessionStart
#: group (session_context.py) already injects ready beads and memory titles, and
#: MEMORY.md is loaded.
_OMIT_SECTIONS = ("### Ready beads", "### nx memory", "### Feedback memories", "### Commit-scope audit")
#: Kept subsections, in file order after the board entry. A hard cut takes the tail.
_KEEP_ORDER = ("### In-progress beads", "### Uncommitted", "### Open PRs", "### Recent commits")
_STUB_BODY = "[no pre-compaction checkpoint for this compaction]"
#: Said once in every COMPACT inject that emits context, the restored checkpoint and the no-restore notice alike
#: (never on a resume, fork or startup, where "after this compaction" is false). The transcript census (T2
#: nexus/post-compaction-resumption-census-2026-11-19) traced the real post-compaction misses to threads that were
#: all blocked while the one unblocked item sat only in the summary, and to a session that waited on a background
#: task without saying so. Each clause is a brake as much as a push (review, T1 directive-critic): it waits until
#: the user's last ask is done, acts on a summary item only when the board, git or beads still show it open (the
#: summary is not the state of record), and never starts work the user held back, work that needs the user's
#: approval, or work another session owns.
_RESUME_DIRECTIVE = (
    "After this compaction, once you have done what the user last asked: act on any open item that has nothing to "
    "wait on ({open_items}). "
    "If all you are doing is waiting on a running task, say what you are waiting on. "
    "Never start work the user held back or asked you to wait on, work that needs the user's approval, or work "
    "another session owns."
)


#: The places named in the compaction text, by (the project has a board entry, the project has beads). Tables of words, so no
#: list literal starts with the name of a program (tests/test_hooks_bare_exec_lint.py).
_OPEN_SOURCES = {(True, True): "the board, git or beads", (True, False): "the board or git",
                 (False, True): "git or beads", (False, False): "git"}
_CHECKED_PLACES = {(True, True): "git, beads and the board", (True, False): "git and the board",
                   (False, True): "git and beads", (False, False): "git"}


def _join(items: list[str], word: str = "and") -> str:
    """``a``, ``a and b``, ``a, b and c`` (*word* ``or`` for a choice)."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {word} " + items[-1]


def _resume_directive(board: bool, beads: bool) -> str:
    """:data:`_RESUME_DIRECTIVE` naming only the places this project has (nexus-sby49.4, S2-2): a board thread and the
    board only with a board entry, beads only with a ``.beads/`` directory; git always. With all three it is the text
    this session's predecessors read."""
    sources = _OPEN_SOURCES[(board, beads)]
    item = f"a summary item {sources} still {'show' if ' ' in sources else 'shows'} open"
    return _RESUME_DIRECTIVE.format(open_items=("a board thread, or " if board else "") + item)


def _checked_places(board: bool, beads: bool) -> str:
    """The places a stale checkpoint is checked against: git, and beads and the board where the project has them."""
    return _CHECKED_PLACES[(board, beads)]


def _state_places(board: bool, beads: bool) -> str:
    """Where the state lives, in the inject intro: version control, and beads and the threads board where they exist."""
    return _join([w for w, on in (("version control", True), ("beads", beads), ("the threads board", board)) if on])


def _has_beads(payload: dict) -> bool:
    """True when the payload's project has a ``.beads/`` directory: the cwd or a parent up to the repository root.
    The cwd is the payload's, then ``CLAUDE_PROJECT_DIR``, never the process cwd (uv starts this script elsewhere)."""
    try:
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else os.environ.get("CLAUDE_PROJECT_DIR", "")
        if not cwd or not os.path.isabs(cwd):
            return False
        here = os.path.realpath(cwd)
        while True:
            if os.path.isdir(os.path.join(here, ".beads")):
                return True
            if os.path.lexists(os.path.join(here, ".git")) or os.path.dirname(here) == here:
                return False
            here = os.path.dirname(here)
    except (OSError, ValueError):
        return False


def _without_beads_section(shaped: str, payload: dict) -> str:
    """*shaped* without its ``### In-progress beads`` subsection when the project has no ``.beads/`` directory: for such a
    project ``nx command-context continuation`` fills it with a one-line placeholder naming why there is no list (no beads
    database here, ``bd`` not installed, ``bd`` failed; nexus-sby49.4, S2-2, GH #1689)."""
    if _has_beads(payload):
        return shaped
    return re.sub(r"(?ms)^### In-progress beads[^\n]*\n.*?(?=^### |\Z)", "", shaped)


def _board_known(checkpoint: str | None, payload: dict) -> bool:
    """Whether the compaction text may name the threads board: only when the checkpoint pre wrote shows pre found an entry.
    With no checkpoint to read, inject cannot ask the service (it makes no ``nx`` call), so the board is not named."""
    if checkpoint is not None:
        heading = re.search(rf"(?m)^## Threads board entry \({_BOARD_PROJECT}/[^)\n]*\)\n+(.*)$", checkpoint)
        if heading is not None and not heading.group(1).startswith("[no board entry"):
            return True
    return False


_ARCHIVE_STAMP = "%Y%m%dT%H%M%SZ"
#: Suffix of the per-session sidecar inject writes: the ``written:`` stamp it last emitted.
_INJECTED_SUFFIX = ".injected"
_NAME_LINE = "- session name: "
#: Subsections of the working-state block that go first when the injection is over its
#: cap, in this order.
_DROP_FIRST = ("### Recent commits", "### Open PRs", "### Uncommitted", "## Running for this session")
_SUMMARY_HEADING = "## Compact summary"
#: The heading post writes, matched whole with its UTC stamp: the embedded threads board can
#: carry a block whose title starts "Compact summary", which a prefix match would take for
#: post's trace. This narrows the collision; a board title with that exact stamp would still match.
_SUMMARY_RE = re.compile(
    rf"(?m)^{re.escape(_SUMMARY_HEADING)} \(\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00\)$"
)


def _now() -> datetime:
    """The wall clock, in one place so a test can fix it."""
    return datetime.now(timezone.utc)


def _config_dir() -> Path:
    return _endpoint_resolve.default_config_dir()


def _checkpoint_dir() -> Path:
    return _config_dir() / "compact-checkpoints"


def _log(level: str, message: str) -> None:
    """One line to ``<config>/logs/hook.log`` and stderr. Never raises."""
    line = f"{_now().isoformat(timespec='seconds')} {level} compact-checkpoint: {message}\n"
    try:
        sys.stderr.write(line)
    except (OSError, ValueError):
        pass
    try:
        logs = _config_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        import _append_atomic  # noqa: PLC0415 -- the plugin's own sibling; this directory is on sys.path

        fd = _append_atomic.open_append_atomic(logs / "hook.log", create=True, exclusive=False, mode=0o666)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001 -- includes the siblings not having loaded
        pass


def _read_payload() -> dict:
    try:
        raw = sys.stdin.read()
    except (OSError, ValueError):
        return {}
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _from_subagent(payload: dict) -> bool:
    """True when the payload carries a non-empty ``agent_id``.

    Claude Code sets it on a hook that fires inside a subagent or teammate, beside the
    parent's ``session_id``. Whether the compaction hooks fire there is undocumented. If they
    do, keyed by session alone they would replace the parent's checkpoint, and a checkpoint of
    their own would carry the parent's board and beads into the subagent. So all three modes
    do nothing (Sam, 2026-11-01, nexus-mtl98); the parent's checkpoint already holds the state.

    Do not key on ``agent_type``: a main session started with ``--agent`` carries it, and no
    ``agent_id``, on every compaction hook (measured on Claude Code 2.1.316). Any non-empty
    value counts, falsy non-strings (``0``, ``false``, ``[]``) included: it fails closed.
    """
    raw = payload.get("agent_id")
    return raw is not None and str(raw).strip() != ""


def _session_id(payload: dict) -> str | None:
    sid = str(payload.get("session_id") or "").strip()
    return sid if _SESSION_ID_RE.match(sid) else None


def _claude_dir() -> Path:
    raw = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(raw) if raw else Path.home() / ".claude"


def _session_name(session_id: str) -> str | None:
    """The session's name (the title of its ``threads`` board entry), or ``None``.

    The hook payload does not carry it. Claude Code keeps one ``<pid>.json`` per live
    session under its config directory's ``sessions/``, with ``sessionId`` and ``name``;
    the ``*.key`` files beside them are not read. A session without a name, or a
    directory that cannot be read, resolves to ``None`` and the board is skipped.
    """
    directory = _claude_dir() / "sessions"
    try:
        entries = sorted(directory.glob("*.json"))[:500]
    except OSError as exc:
        _log("WARNING", f"cannot list {directory}: {exc}; the board entry is skipped")
        return None
    for path in entries:
        try:
            if path.stat().st_size > 65536:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("sessionId") == session_id:
            name = str(data.get("name") or "").strip()
            if name and len(name) <= 128 and name.isprintable():
                return name
            _log("WARNING", f"{path.name} matches session {session_id} but carries no usable name; "
                            "the board entry is skipped")
            return None
    _log("WARNING", f"no {directory}/*.json carries session id {session_id} ({len(entries)} files read); "
                    "Claude Code's sessions layout may have changed; the board entry is skipped")
    return None


def _nx_command() -> list[str] | None:
    exe = _cli_lookup.resolve("nx")
    return [exe] if exe else None


def _decode(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value if isinstance(value, str) else ""


def _cap(text: str) -> str:
    data = text.encode("utf-8")
    if len(data) <= _OUTPUT_CAP_BYTES:
        return text
    return data[:_OUTPUT_CAP_BYTES].decode("utf-8", "ignore") + "\n[output truncated]\n"


def _run_nx(args: list[str], cwd: str | None, timeout: float) -> tuple[str, str | None]:
    """``(stdout, error)``. On a timeout the partial output is kept only if it reached the pipe
    (a child that block-buffers its stdout loses it); the error line is always written. Never raises."""
    base = _nx_command()
    if base is None:
        return "", "the nx CLI was not found"
    try:
        result = subprocess.run(
            [*base, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(timeout, 0.5), cwd=cwd if cwd and os.path.isdir(cwd) else None, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return _decode(exc.stdout), f"`nx {' '.join(args)}` timed out after {timeout:g}s"
    except (subprocess.SubprocessError, OSError) as exc:
        return "", f"`nx {' '.join(args)}` failed to start: {type(exc).__name__}: {exc}"
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-1:] or [""]
        return result.stdout, f"`nx {' '.join(args)}` exited {result.returncode}: {tail[0][:200]}"
    return result.stdout, None


#: Seconds the running-work read may take. It is an addition to the checkpoint, never a reason to hold compaction.
_WORK_TIMEOUT_S = 3.0


def _running_work_section(cwd: str | None) -> list[str]:
    """The background work this session's own identity still has running (RDR-253 "Background work": the checkpoint
    lists it by identity after a ``/clear``), as checkpoint lines; ``[]`` on any failure, and when there is none.

    ``nx identity work list --running --json`` with no argument is the caller's own identity, which ``nx`` resolves itself
    through the token file of its nearest Claude ancestor, so this reads no token. A running row of an identity that is
    not alive is stale and is not listed. Never raises; one try, no retry."""
    try:
        base = _nx_command()
        if base is None:
            return []
        done = subprocess.run(
            [*base, "identity", "work", "list", "--running", "--json"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=_WORK_TIMEOUT_S, cwd=cwd if cwd and os.path.isdir(cwd) else None, check=False)
        if done.returncode != 0:
            return []
        rows = json.loads(done.stdout)["work"]
        # A worktree row whose directory is gone (an agent's isolation worktree the harness removed) is not listed.
        lines = [f"- {r['kind']} {r['ref']}" for r in rows if isinstance(r, dict) and r.get("kind") and r.get("ref")
                 and not (r["kind"] == "worktree" and os.path.isabs(str(r["ref"])) and not os.path.isdir(str(r["ref"])))]
    except Exception:  # noqa: BLE001 — an addition to the checkpoint: any failure leaves it out, silently
        return []
    if not lines:
        return []
    return ["## Background work this identity still has running\n",
            "(registered with `nx identity work register`; each row is the session's own, and a restart ends the waits, "
            "watchers and lab runs among them)\n", _cap("\n".join(lines)).rstrip() + "\n"]


def _write_atomic(path: Path, text: str) -> None:
    """Write *text* to *path* through a temp file in the same directory. ``mkstemp`` creates it mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


#: A superseded checkpoint's name: ``<session>.<UTC stamp>.md``.
_ARCHIVE_NAME_RE = re.compile(r"\.\d{8}T\d{6}Z\.md$")


def _is_unused_current(path: Path) -> bool:
    """True for a current ``<session>.md`` no compaction has used yet (nexus-ct9sv).

    Used means post appended a summary, or the ``.injected`` sidecar holds its ``written:``
    stamp (inject emitted it). A stub, a file with no usable stamp (the test inject applies:
    ``_written_age``), and one that cannot be read have nothing to restore and are not unused.
    Archives and temp files are never current.
    """
    if path.suffix != ".md" or path.name.startswith(".tmp-") or _ARCHIVE_NAME_RE.search(path.name):
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    written = _written_stamp(text)
    if _written_age(text) is None or _summarized(text):
        return False
    try:
        injected = path.with_name(f"{path.stem}{_INJECTED_SUFFIX}").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        injected = ""
    return injected != written


def _archive_and_prune(directory: Path, session_id: str, now: float) -> None:
    """Keep the last few superseded checkpoints of this session; drop files past two days.

    A current checkpoint no compaction has used yet (of any session) is kept until ``_MAX_AGE_S``
    instead, so another session's pre cannot delete an idle session's checkpoint before its
    deferred compaction is used (nexus-ct9sv). This session's own current file was archived
    above, so it is never the exempt one."""
    current = directory / f"{session_id}.md"
    if current.is_file():
        stamp = datetime.fromtimestamp(current.stat().st_mtime, timezone.utc).strftime(_ARCHIVE_STAMP)
        try:
            os.replace(current, directory / f"{session_id}.{stamp}.md")
        except OSError as exc:
            _log("WARNING", f"could not archive the previous checkpoint: {exc}")
    pattern = re.compile(rf"^{re.escape(session_id)}\.\d{{8}}T\d{{6}}Z\.md$")
    archives = sorted((p for p in directory.iterdir() if pattern.match(p.name)), key=lambda p: p.name)
    for old in archives[:-_KEEP_ARCHIVES]:
        try:
            old.unlink()
        except OSError:
            pass
    # Decide every verdict before deleting anything: a sidecar removed first would make its
    # checkpoint look unused. A file no older than the short limit is never read.
    doomed: list[tuple[Path, float]] = []
    for path in directory.iterdir():
        try:
            if path.is_file() and (path.suffix in (".md", _INJECTED_SUFFIX) or path.name.startswith(".tmp-")):
                mtime = path.stat().st_mtime
                age = now - mtime
                if age > _PRUNE_AFTER_S and age > (_MAX_AGE_S if _is_unused_current(path) else _PRUNE_AFTER_S):
                    doomed.append((path, mtime))
        except OSError:
            continue
    for path, mtime in doomed:
        try:
            if path.stat().st_mtime != mtime:
                continue  # rewritten since the verdict (another session's pre or a post): it is not the file judged
            path.unlink()
        except OSError:
            continue


def _shape_state(state: str) -> str:
    """The continuation output reordered for a cut from the tail, minus what is not kept.

    Drops the skill's ``**Target file:**`` and ``**Topic:**`` lines (a stray handoff-write cue)
    and the omitted subsections, and puts the kept ones in ``_KEEP_ORDER``; the lines before
    the first ``### `` heading (cwd, branch, HEAD) stay first.
    """
    lines = [ln for ln in state.splitlines(keepends=True) if not ln.startswith(("**Target file:**", "**Topic:**"))]
    pieces = re.split(r"(?m)^(?=### )", "".join(lines))
    preamble = pieces[0] if pieces and not pieces[0].startswith("### ") else ""
    preamble = re.sub(r"(?m)^## Working state\s*\n", "", preamble).strip()
    sections = [p for p in pieces if p.startswith("### ") and not p.startswith(_OMIT_SECTIONS)]
    ordered: list[str] = []
    for prefix in _KEEP_ORDER:
        ordered += [p for p in sections if p.startswith(prefix)]
    ordered += [p for p in sections if not p.startswith(_KEEP_ORDER)]
    return "\n\n".join(x for x in [preamble, *(p.strip() for p in ordered)] if x)


def _has_session_line(body: str, session_id: str) -> bool:
    """True when *body* has a ``session: <session_id>`` line, anywhere (the board rule puts one on the
    entry's first line; a block-level line matches too). The id must be the whole value."""
    return re.search(
        rf"(?mi)^[ \t]*(?:[-*][ \t]+)?session[ \t]*:[ \t]*{re.escape(session_id)}[ \t]*\r?$", body
    ) is not None


def _mono() -> float:
    """Monotonic seconds; the board lookup's clock, a seam for tests."""
    return time.monotonic()


_LISTING_ROW_RE = re.compile(r"^\[(\d+)\] " + re.escape(_BOARD_PROJECT) + r"/(.*)$")


def _listing_rows(listing: str) -> list[tuple[str, str, str]]:
    """``(id, title, timestamp)`` for each ``[id] threads/<title>  (<access>, <timestamp>)`` row of a
    ``nx memory list`` or ``search`` listing; the timestamp is ``""`` when the row has none."""
    rows: list[tuple[str, str, str]] = []
    for line in listing.splitlines():
        match = _LISTING_ROW_RE.match(line)
        if match is None:
            continue
        title, sep, tail = match.group(2).rpartition("  (")
        if not sep:
            rows.append((match.group(1), match.group(2), ""))
        else:
            rows.append((match.group(1), title, tail.rstrip(")").rpartition(",")[2].strip()))
    return rows


def _board_by_title(
    name: str, cwd: str | None, timeout: float, missing: str = "",
) -> tuple[str, str | None]:
    """The ``threads`` entry titled exactly *name*, as ``(body, error)``.

    ``nx memory get --title`` is exact-then-prefix and does not print the title it resolved,
    so a session ``linda`` with no entry would get ``linda_2``'s board. The listing is read
    for the exact title and the entry is fetched by its id. The listing and the get share
    *timeout*: neither is started with less than ``_MIN_CALL_S`` left. *missing* leads the
    error for an absent title (it names the session-line lookup that failed first).
    """
    started = _mono()
    if timeout < _MIN_CALL_S:
        return "", "the board lookup's time budget was spent before the exact-title listing"
    listing, error = _run_nx(["memory", "list", "--project", _BOARD_PROJECT], cwd, timeout)
    if error:
        return "", error
    entry_id = next((row_id for row_id, title, _ts in _listing_rows(listing) if title == name), None)
    if entry_id is None:
        return "", f"{missing}none is titled exactly {name!r}" if missing else (
            f"no {_BOARD_PROJECT} entry is titled exactly {name!r}")
    left = timeout - (_mono() - started)
    if left < _MIN_CALL_S:
        return "", f"the board lookup's time budget was spent before fetching the entry titled {name!r}"
    return _run_nx(["memory", "get", entry_id, "--project", _BOARD_PROJECT], cwd, left)


def _identity_line(body: str) -> str:
    """The entry's fenced ``identity:`` line value, or ``""`` (RDR-253 Step 5)."""
    m = re.search(r"(?m)^identity:[ \t]*(i[0-9]+)[ \t\r]*$", body)
    return m.group(1) if m else ""


def _board_entry(
    session_id: str, name: str | None, cwd: str | None, timeout: float, identity: str = "",
) -> tuple[str, str, str, str | None]:
    """The session's ``threads`` entry as ``(title, body, how, error)``; *how* is ``identity``, ``session id`` or
    ``exact title`` (empty when nothing was found).

    RDR-253 Step 5: with *identity* (from the token files) the search is for the identity first, and an entry whose
    ``identity:`` line names it wins whatever its ``session:`` line says, so the entry is found after ``/clear``. An
    entry whose identity line names another seat is never this session's, even with a matching session line.

    A Desktop session's handle differs from its name, and the board entry is filed under the
    handle (nexus-3lcda), so the name cannot find it. Board entries carry a ``session: <id>``
    line: one full-text search of ``threads`` for the id (at most ``_SEARCH_TIMEOUT_S``), then the
    first few hits are fetched, newest first by the listing's timestamp, and the first whose body
    really has that line wins (a peer's entry can mention the id; two entries can carry it). That
    phase ends by ``_SESSION_PHASE_S``. With no such entry, the entry titled exactly *name* is the
    fallback, and spends what is left of *timeout*: the whole lookup is inside *timeout*, no call
    is started with less than ``_MIN_CALL_S`` of it left, and each call gets at most what is left.
    """
    started = _mono()

    def left() -> float:
        return timeout - (_mono() - started)

    def phase_left() -> float:
        return min(left(), _SESSION_PHASE_S - (_mono() - started))

    error: str | None = None
    # the identity phase searches for both words of the line (full-text: "identity" AND the id), which keeps most prose
    # mentions out of the candidates; a hit is taken only when its body really has the line
    for query, how in (((f"identity: {identity}", "identity"),) if identity else ()) + ((session_id, "session id"),):
        found, error = _search_phase(query, how, session_id, identity, cwd, phase_left)
        if found is not None:
            return found
    if not name:
        return "", "", "", error or f"no {_BOARD_PROJECT} entry carries a session: line for this session id"
    missing = "" if error else f"no {_BOARD_PROJECT} entry carries `session: {session_id}` and "
    body, title_error = _board_by_title(name, cwd, left(), missing)
    if body.strip() and identity and _identity_line(body) not in ("", identity):
        # a same-named entry of another seat is not ours (two sessions with one display name)
        return "", "", "", f"the entry titled {name!r} names another identity ({_identity_line(body)})"
    if title_error and error:
        title_error = f"{title_error} (the session-line search also failed: {error})"
    return (name, body, "exact title", title_error) if body.strip() else ("", body, "", title_error)


def _search_phase(
    query: str, how: str, session_id: str, identity: str, cwd: str | None, phase_left,
) -> tuple[tuple[str, str, str, None] | None, str | None]:
    """One full-text search of ``threads`` for *query*, its first hits fetched newest first; the first body that is
    this session's wins. Returns ``(found, error)``."""
    error: str | None = None
    if phase_left() >= _MIN_CALL_S:
        listing, error = _run_nx(
            ["memory", "search", query, "--project", _BOARD_PROJECT], cwd,
            min(_SEARCH_TIMEOUT_S, phase_left()),
        )
        if not error:
            rows: list[tuple[str, str, str]] = []
            for row in _listing_rows(listing):
                if row[0] not in (r[0] for r in rows):
                    rows.append(row)
            candidates = sorted(rows[:_SESSION_CANDIDATES], key=lambda r: r[2], reverse=True)
            unfetched: list[str] = []
            for i, (row_id, title, _ts) in enumerate(candidates):
                if phase_left() < _MIN_CALL_S:
                    unfetched.extend(f"[{r[0]}] the time budget ran out" for r in candidates[i:])
                    break
                body, get_error = _run_nx(["memory", "get", row_id, "--project", _BOARD_PROJECT], cwd, phase_left())
                if get_error:
                    unfetched.append(f"[{row_id}] {get_error}")
                    continue
                own = _identity_line(body)
                if how == "identity" and own == identity:
                    return (title, body, "identity", None), None
                # identity known: an entry naming another seat is never ours; unknown (a Desktop session with no
                # token file): our own session line is trusted whatever identity the entry names
                if how == "session id" and _has_session_line(body, session_id) and (not identity or own in ("", identity)):
                    return (title, body, "session id", None), None
            if unfetched:
                # Hits that were never read cannot be called absent (review r2 L2).
                error = "the session-line search found hits that could not be fetched: " + "; ".join(unfetched)
    else:
        error = "the board lookup's time budget left no room for the session-line search"
    return None, error


def _git_worktrees(cwd: str | None, timeout: float) -> list[tuple[str, str]]:
    """``(path, branch)`` for each worktree of the repository at *cwd* (``git worktree list``).

    *branch* is the short branch name, or ``""`` for a detached or bare worktree. Never raises.
    """
    git = _cli_lookup.resolve("git")
    if not cwd or not os.path.isdir(cwd) or not git:
        return []
    try:
        result = subprocess.run(
            [git, "-C", cwd, "worktree", "list", "--porcelain"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        _log("WARNING", f"pre: `git worktree list` failed: {type(exc).__name__}: {exc}")
        return []
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-1:] or [""]
        _log("WARNING", f"pre: `git worktree list` exited {result.returncode}: {tail[0][:200]}")
        return []
    rows: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if line.startswith("worktree "):
            rows.append((line[len("worktree "):].strip(), ""))
        elif line.startswith("branch ") and rows:
            rows[-1] = (rows[-1][0], line[len("branch "):].strip().removeprefix("refs/heads/"))
    return rows


def _last_active(path: str) -> float:
    """When the worktree last moved: the newest mtime of its git dir's ``logs/HEAD``, ``HEAD``
    and ``index`` (a commit, a checkout, a stage). Reads the ``.git`` pointer file, so no git
    process is spawned. ``0.0`` when none can be read."""
    try:
        pointer = (Path(path) / ".git").read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):  # ValueError: a NUL in the path
        return 0.0
    if not pointer.startswith("gitdir:"):
        return 0.0
    gitdir = Path(pointer[len("gitdir:"):].strip())
    if not gitdir.is_absolute():
        gitdir = Path(path) / gitdir
    newest = 0.0
    for leaf in ("logs/HEAD", "HEAD", "index"):
        try:
            newest = max(newest, (gitdir / leaf).stat().st_mtime)
        except (OSError, ValueError):  # ValueError: a NUL in the pointer
            continue
    return newest


#: The most other-worktree lines a checkpoint header lists; the rest are counted.
_OTHER_WORKTREES_SHOWN = 5


def _session_worktrees(
    name: str | None, cwd: str | None, board: str = "",
) -> tuple[str | None, list[tuple[str, str, float]]]:
    """The session's worktree and the other candidates, as ``(chosen, others)``.

    The payload's ``cwd`` is where the session was launched, which for a session that works
    in its own worktree is the shared primary checkout: its branch and HEAD are not the
    session's. A worktree is a candidate when its directory is named after the session,
    ``<name>`` or ``<name>-<topic>`` (``nexus-wt/marlowe-owner-onestmt``); ``linda_2`` is
    not a topic of ``linda``. Candidates rank by, in order:

    1. a board ``worktree:`` line names its path (nexus-ct74m);
    2. the session worked in it most recently, by its own reflog
       (:func:`_session_facts.last_work_time`: its newest commit, or its creation when newer): the
       session's newest commit, not its cwd, says where it works (nexus-ct74m: tamsin's checkpoint
       named the cwd's worktree, a day stale);
    3. the launch ``cwd`` is inside it (a session started in its own worktree);
    4. the board entry names its path (``nexus-wt/marlowe-rdr189-p13``);
    5. its branch carries a bead a board ``ref:`` line names, or a child of one (the
       convention is ``feature/<bead-id>-<slug>``; ``ref: nexus-z1d0l.1`` names
       ``feature/nexus-z1d0l.1.3-x``, and ``ref: nexus-z1d0l.1.3`` does not name
       ``feature/nexus-z1d0l.1-x``);
    6. its directory is exactly ``<name>`` (7.92.0's only rule);
    7. it was active most recently (:func:`_last_active`).

    The rest come back as ``(path, branch, last_active)`` so the checkpoint can list them.
    Never raises: a failure keeps the launch directory.
    """
    if not name:
        return None, []
    try:
        declared_paths = _session_facts.board_worktree(board)

        def declared_here(path: str) -> bool:
            real = os.path.normcase(os.path.realpath(path))
            return any(os.path.normcase(os.path.realpath(d)) == real for d in declared_paths)

        # A board worktree: line names the session's worktree whatever its directory is called.
        candidates = [
            (path, branch) for path, branch in _git_worktrees(cwd, _GIT_TIMEOUT_S)
            if (Path(path).name == name or Path(path).name.startswith(name + "-") or declared_here(path))
            and os.path.isdir(path)
        ]
        if not candidates:
            return None, []
        refs = "\n".join(ln for ln in board.splitlines() if re.match(r"^\s*ref:", ln))
        ref_ids = {m.group(0) for m in _REF_ID_RE.finditer(refs)}
        # Both sides take the platform's one spelling before the os.sep prefix test, so the
        # test does not rely on realpath alone to normalize git's forward slashes and a
        # drive letter's case on Windows (defensive; realpath does both there today).
        def canon(p: str) -> str:
            return os.path.normcase(os.path.normpath(os.path.realpath(p)))

        launch = canon(cwd) if cwd else ""

        def inside(path: str) -> bool:
            real = canon(path)
            return bool(launch) and (launch == real or launch.startswith(real + os.sep))

        def path_named(path: str) -> bool:
            return re.search(rf"[/\\]{re.escape(Path(path).name)}(?![\w-])", board) is not None

        def ref_named(branch: str) -> bool:
            return any(re.search(rf"(?:^|/){re.escape(bead)}(?:$|[-/.])", branch) for bead in ref_ids)

        declared = {canon(p) for p in declared_paths}
        ranked = sorted(
            ((path, branch, _last_active(path)) for path, branch in candidates),
            key=lambda row: (canon(row[0]) in declared, _session_facts.last_work_time(row[0]), inside(row[0]),
                             path_named(row[0]), ref_named(row[1]), Path(row[0]).name == name, row[2]),
            reverse=True,
        )
    except Exception as exc:  # noqa: BLE001 -- a lookup failure keeps the launch directory, never the checkpoint
        _log("WARNING", f"pre: worktree lookup failed: {type(exc).__name__}: {exc}")
        return None, []
    return ranked[0][0], ranked[1:]


def _other_worktree_lines(others: list[tuple[str, str, float]]) -> list[str]:
    """Header lines for the candidates not chosen, newest first, capped."""
    lines = []
    for path, branch, active in sorted(others, key=lambda row: row[2], reverse=True)[:_OTHER_WORKTREES_SHOWN]:
        when = datetime.fromtimestamp(active, timezone.utc).strftime("%Y-%m-%dT%H:%MZ") if active else "unknown"
        lines.append(f"- other worktree: {path} [{branch or 'detached'}], last active {when}")
    if len(others) > _OTHER_WORKTREES_SHOWN:
        lines.append(f"- other worktrees: {len(others) - _OTHER_WORKTREES_SHOWN} more not listed")
    if others:
        lines.append("- worktree choice: if it is wrong, read the right worktree's git state before acting")
    return lines


def _named_exactly(token: str, text: str) -> bool:
    """*token* occurs in *text* as a whole id: ``nexus-z1d0l.1`` is not named by ``nexus-z1d0l.1.5``."""
    return re.search(rf"(?<![\w.-]){re.escape(token)}(?![\w-]|\.\w)", text) is not None


def _filter_in_progress(shaped: str, board: str) -> str:
    """Keep the in-progress beads the board entry names, and their children; fail open.

    Every session claims beads under one assignee, so the in-progress list is everyone's,
    and the board entry's ``ref:`` lines are this session's own record of its beads (a
    ``waiting_on:`` line names peers' beads, so it is not read). Rows are read by
    ``bd list``'s row shape (a status glyph, then the id), so any repo's id prefix works.
    The list is left whole when it has no bead rows (``bd`` unavailable) or when the board
    names none of them (another repo, a board written before the session's newest claim,
    a board naming only closed beads): dropping the session's own bead is worse than
    keeping other sessions'. ``bd`` caps the list (``--limit``), so the count says "listed".
    """
    match = re.search(r"(?ms)^(### In-progress beads[^\n]*\n)(.*?)(?=^### |\Z)", shaped)
    refs = "\n".join(ln for ln in board.splitlines() if re.match(r"^\s*ref:", ln))
    if match is None or not refs:
        return shaped
    rows: list[tuple[str, str]] = []
    for line in match.group(2).splitlines():
        row = _BD_ROW_RE.match(line)
        if row:
            rows.append((row.group(1), line))

    def mine(bead_id: str) -> bool:
        parts = bead_id.split(".")
        return any(_named_exactly(".".join(parts[:n]), refs) for n in range(len(parts), 0, -1))

    kept = [line for bead_id, line in rows if mine(bead_id)]
    if not kept:
        return shaped
    note = (f"({len(kept)} of the {len(rows)} in-progress beads listed: the ones this session's board entry "
            "names; the others are not named on the board, which may include a bead claimed since it was written)")
    body = "\n".join([*kept, note]) + "\n\n"
    return shaped[: match.start(2)] + body + shaped[match.end(2):].lstrip("\n")


def _written_age(text: str, now: datetime | None = None) -> float | None:
    """Seconds since the checkpoint's own ``written:`` stamp, or ``None`` when it is missing,
    unparseable, in the future beyond clock skew, or older than ``_MAX_AGE_S``.

    Only the header (before the first ``## `` heading) is read. The file's mtime is never
    consulted: post rewrites the file, so an old checkpoint would look new.
    """
    header = text.split("\n## ", 1)[0]
    match = _WRITTEN_RE.search(header)
    if match is None:
        return None
    try:
        stamp = datetime.fromisoformat(match.group(1))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    age = ((now or _now()) - stamp).total_seconds()
    return age if -_SKEW_S <= age <= _MAX_AGE_S else None


def _written_stamp(text: str) -> str | None:
    match = _WRITTEN_RE.search(text.split("\n## ", 1)[0])
    return match.group(1) if match else None


def _summarized(text: str) -> bool:
    """True when a post already appended a summary: an earlier compaction used this file.

    Only post's own trace counts. Inject may run before post (it did in the live runs
    measured), so a trace inject left would make post discard this compaction's own checkpoint.
    """
    return _SUMMARY_RE.search(text) is not None


#: Wall clock for one fact lookup (bd, git ls-remote, gh); they run beside continuation.
_FACT_TIMEOUT_S = 8.0
#: The fact checks' own budget, from their start: whatever is not done by then is cut off and said so, so
#: the checkpoint is written inside the hook's 45 s (hooks.json) whatever the box's load.
_FACTS_BUDGET_S = 14.0
#: The most CI runs and PRs one checkpoint looks up; the rest are counted as not checked.
_MAX_REMOTE_LOOKUPS = 6
_CRON_NOTE = ("session-only crons and reminders live inside Claude Code and no file shows them: "
              "run CronList after this compaction")


def _pool(n: int):
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415 -- only pre needs it

    return ThreadPoolExecutor(max_workers=max(1, n))


def _gather(jobs: dict, deadline: float) -> tuple[dict, int]:
    """``({key: result}, cut)``: each job's result by *deadline* (monotonic); a job not done, or raising, is cut."""
    from concurrent.futures import TimeoutError as FuturesTimeout  # noqa: PLC0415

    got, cut = {}, 0
    for key, job in jobs.items():
        try:
            got[key] = job.result(timeout=max(0.0, deadline - time.monotonic()))
        except FuturesTimeout:
            cut += 1
        except Exception as exc:  # noqa: BLE001 -- one lookup's failure is that lookup not checked
            _log("WARNING", f"pre: fact lookup {key!r} failed: {type(exc).__name__}: {exc}")
            cut += 1
    return got, cut


def _board_facts(board: str, cwd: str | None, deadline: float, payload: object = None) -> tuple[list[str], list[str]]:
    """``(lines, unchecked)``: the board's ref, waiting_on, due and worktree lines checked against the facts."""
    sf = _session_facts
    try:
        release_tags = _release_tag_check(payload) is True
    except Exception:  # noqa: BLE001 -- the checkpoint is written whatever the settings say
        release_tags = False
    wanted = sf.board_wants(board, release_tags)
    git, bd, gh = _cli_lookup.resolve("git"), _cli_lookup.resolve("bd"), _cli_lookup.resolve("gh")
    runs = sorted(wanted.runs)
    prs = sorted(wanted.prs)
    unchecked: list[str] = []
    if len(runs) > _MAX_REMOTE_LOOKUPS or len(prs) > _MAX_REMOTE_LOOKUPS:
        unchecked.append(f"only the first {_MAX_REMOTE_LOOKUPS} CI runs and PRs were looked up")
    runs, prs = runs[:_MAX_REMOTE_LOOKUPS], prs[:_MAX_REMOTE_LOOKUPS]
    pool = _pool(2 + len(runs) + len(prs))
    try:
        jobs = {"beads": pool.submit(sf.resolve_beads, wanted.beads, bd, cwd, _FACT_TIMEOUT_S),
                "tags": pool.submit(sf.resolve_tags, wanted.engine_tags | wanted.client_tags, git, cwd, _FACT_TIMEOUT_S)}
        jobs.update({("run", r): pool.submit(sf.resolve_run, repo, r, gh, cwd, _FACT_TIMEOUT_S) for repo, r in runs})
        jobs.update({("pr", pr): pool.submit(sf.resolve_pr, *pr, gh, cwd, _FACT_TIMEOUT_S) for pr in prs})
        got, cut = _gather(jobs, deadline)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    facts = sf.Facts(release_tags=release_tags)
    for key, why_key in (("beads", "beads"), ("tags", "tags")):
        if key in got:
            value, why = got[key]
            setattr(facts, key, value)
            if why:
                unchecked.append(why)
        else:
            unchecked.append(f"{why_key} not checked: the lookup failed or ran out of time")
    facts.runs = {k[1]: v for k, v in got.items() if isinstance(k, tuple) and k[0] == "run" and v is not None}
    facts.prs = {k[1]: v for k, v in got.items() if isinstance(k, tuple) and k[0] == "pr" and v is not None}
    if len(facts.runs) < len(runs) or len(facts.prs) < len(prs):
        unchecked.append("some CI runs or PRs not checked: gh missing, failed, timed out or the repository is not ours")
    verdict = sf.verify(board, facts, _now())
    lines = list(verdict.lines)
    lines.append(f"- checked {verdict.checked} ref/waiting_on line(s) against a bead, tag, CI run or PR"
                 + (f"; {verdict.unresolved} line(s) name one that no lookup answered" if verdict.unresolved else "")
                 + (f"; {verdict.opaque} line(s) name none (a person, a branch, a deploy): read those yourself"
                    if verdict.opaque else ""))
    if cut:
        unchecked.append(f"{cut} lookup(s) cut off by the checks' time budget")
    return lines, unchecked


def _worktree_lines(board: str, worktree: str | None, others: list[tuple[str, str, float]],
                    deadline: float, payload: object = None) -> tuple[list[str], list[str]]:
    """Worktrees holding work no thread names, newest ``MAX_WORKTREES`` first, read in parallel."""
    sf = _session_facts
    git = _cli_lookup.resolve("git")
    if not git:
        return [], ["worktrees not checked: git not found"]
    # The chosen worktree first, whatever the cap; then the others, newest first.
    rest = sorted(((p, b) for p, b, _a in others), key=lambda t: sf.last_work_time(t[0]), reverse=True)
    trees = ([(worktree, "")] if worktree else []) + rest
    unchecked = []
    if len(trees) > sf.MAX_WORKTREES:
        unchecked.append(f"only the newest {sf.MAX_WORKTREES} of {len(trees)} worktrees were checked for work")
        trees = trees[: sf.MAX_WORKTREES]
    base, report = _integration_base(payload)
    pool = _pool(min(len(trees), 6))
    try:
        jobs = {p: pool.submit(sf.worktree_work, p, b, git, 3.0, base, report) for p, b in trees}
        got, cut = _gather(jobs, deadline)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    lines, more = sf.unboarded([got[p] for p, _b in trees if p in got], board)
    if cut:
        more.append(f"{cut} worktree(s) not checked: the time budget ran out")
    return lines, unchecked + more


def _running_lines(session_id: str, worktrees: list[str], cwd: str | None) -> list[str]:
    """What runs for this session: background tasks, processes in its worktrees, durable crons."""
    sf = _session_facts
    crons = sf.durable_crons([*worktrees, *([cwd] if cwd else [])], session_id)
    if sys.platform == "win32":
        return ["- background tasks and processes: not listed on Windows",
                *(f"- durable cron: {c}" for c in crons), f"- {_CRON_NOTE}"]
    table = sf.process_table()
    # The hook's own line (its parents, and the continuation it runs beside this listing) is not the session's work.
    mine = sf.ancestors(table, os.getpid()) | {p.pid for p in sf.descendants(table, os.getpid())}
    tasks = sf.background_tasks(session_id, _claude_dir() / "sessions", table, exclude=mine)
    why = ("no process table" if not table else
           f"no {_claude_dir() / 'sessions'}/*.json names this session" if tasks is None else "")
    task_pids = {q.pid for t in tasks or [] for q in [t, *sf.descendants(table, t.pid)]}
    claude = sf.claude_pid(session_id, _claude_dir() / "sessions")
    skip = mine | task_pids | ({claude} if claude else set())
    cwds = sf.process_cwds() if worktrees and table else None
    procs = sf.worktree_processes(table, cwds, worktrees, skip) if cwds is not None else (None if worktrees else [])
    return sf.task_lines(tasks, procs, crons, cron_note=_CRON_NOTE, why_not=why)


def _facts_sections(session_id: str, board: str, board_error: str | None, worktree: str | None,
                    others: list[tuple[str, str, float]], cwd: str | None, payload: object = None) -> list[str]:
    """The checkpoint's two checked sections (nexus-ct74m). Never raises: a failure is one line in the file."""
    deadline = time.monotonic() + _FACTS_BUDGET_S
    out = [f"## Board checked against the facts\n\n(checked {_now().isoformat(timespec='seconds')})\n"]
    try:
        if not board.strip():
            # Without the board nothing can be stale and no worktree can be called unnamed.
            out.append(f"- not checked: the board entry was not read ({_one_line(board_error or 'empty')})")
        else:
            pool = _pool(2)
            try:
                jobs = {"board": pool.submit(_board_facts, board, cwd, deadline, payload),
                        "trees": pool.submit(_worktree_lines, board, worktree, others, deadline, payload)}
                got, _cut = _gather(jobs, deadline + 1.0)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            lines, unchecked = got.get("board", ([], ["board lines not checked: the time budget ran out"]))
            tree_lines, tree_unchecked = got.get("trees", ([], ["worktrees not checked: the time budget ran out"]))
            out.append("\n".join([*lines, *tree_lines, *(f"- {u}" for u in [*unchecked, *tree_unchecked])]))
    except Exception as exc:  # noqa: BLE001 -- the checkpoint is written whatever this finds
        _log("WARNING", f"pre: board check failed: {type(exc).__name__}: {exc}")
        out.append(f"- [board check failed: {type(exc).__name__}]")
    out.append(f"\n## Running for this session\n\n(listed {_now().isoformat(timespec='seconds')})\n")
    try:
        trees = [t for t in [worktree, *(p for p, _b, _a in others)] if t]
        out.append("\n".join(_running_lines(session_id, trees, cwd)))
    except Exception as exc:  # noqa: BLE001
        _log("WARNING", f"pre: task listing failed: {type(exc).__name__}: {exc}")
        out.append(f"- [task listing failed: {type(exc).__name__}]")
    return ["\n".join(out) + "\n"]


def run_pre(payload: dict) -> str:
    """Write the checkpoint. Returns the outcome the probe line reports."""
    session_id = _session_id(payload)
    if session_id is None:
        _log("WARNING", "pre: the payload carried no usable session id; nothing written")
        return "skipped: no usable session id"
    started = time.monotonic()
    # A lone surrogate in the payload would make the UTF-8 write raise and write nothing.
    trigger = str(payload.get("trigger") or "unknown")[:32].encode("utf-8", "replace").decode("utf-8")
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    name = _session_name(session_id)
    # The board is read first: its ref: lines choose between the session's worktrees.
    identity = _identity_lookup.lookup(session_id, _config_dir())[0] if _identity_lookup is not None else ""
    board_title, board, board_how, board_error = _board_entry(session_id, name, cwd, _BOARD_TIMEOUT_S, identity)
    if board_error and name:
        _log("WARNING", f"pre: board entry for {name!r}: {board_error}")
    elif board_error:
        _log("INFO", f"pre: no board entry for session {session_id} (it has no name): {board_error}")
    worktree, other_worktrees = _session_worktrees(name, cwd, board)
    if worktree:
        cwd = worktree

    left = _TOTAL_BUDGET_S - (time.monotonic() - started)
    pool = _pool(1)
    try:
        # The fact checks run beside continuation, so they add no wall clock unless they are the slower;
        # they hold their own budget, and one second past it they are dropped, never waited on.
        checked = pool.submit(_facts_sections, session_id, board, board_error, worktree, other_worktrees, cwd, payload)
        state, error = _run_nx(["command-context", "continuation"], cwd, max(1.0, min(_NX_TIMEOUT_S, left)))
        state_stamp = _now().isoformat(timespec="seconds")
        got, _cut = _gather({"checks": checked}, time.monotonic() + _FACTS_BUDGET_S + 2.0)
        checks = got.get("checks") or ["## Board checked against the facts\n\n- [checks cut off: the time budget ran out]\n"]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if error:
        _log("WARNING", f"pre: {error}")

    parts = [
        "# Compaction checkpoint\n",
        f"- session: {session_id}",
        f"- trigger: {trigger}",
        f"- written: {_now().isoformat(timespec='seconds')}",
    ]
    if name:
        parts.append(f"{_NAME_LINE}{name}")
    if worktree:
        parts.append(f"- worktree: {worktree}")
        parts.extend(_other_worktree_lines(other_worktrees))
    elif name:
        parts.append(f"- worktree: none named {name} or {name}-*; the working state is the launch directory's")
    parts.append("")
    if name or board.strip():
        parts.append(f"## Threads board entry ({_BOARD_PROJECT}/{board_title or name})\n")
        if board.strip():
            parts.append(f"(read {_now().isoformat(timespec='seconds')}; each thread says what its session last wrote, "
                         "and the next section checks it)\n")
            parts.append(_cap(board).rstrip() + "\n")
        else:
            parts.append(f"[no board entry: {board_error or 'empty'}]\n")
    parts.extend(checks)
    parts.extend(_running_work_section(cwd))
    parts.append(f"## Working state\n\n(nx command-context continuation, run {state_stamp}; old tool output is "
                 "as of when it ran)\n")
    shaped = _without_beads_section(_filter_in_progress(_shape_state(state), board), payload)
    if shaped:
        parts.append(_cap(shaped).rstrip() + "\n")
    if error:
        parts.append(f"[working state incomplete: {error}]\n")
    directory = _checkpoint_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    _archive_and_prune(directory, session_id, time.time())
    _write_atomic(directory / f"{session_id}.md", "\n".join(parts) + "\n")
    pointer = _write_resume_pointer(board, shaped, worktree, cwd, started, _POINTER_DEADLINE_S, "pre")
    board_note = f"board: {board_how}" if board_how and board.strip() else f"board: none ({_one_line(board_error or 'empty')})"
    return f"wrote checkpoint ({board_note}{'; working state incomplete' if error else ''}; resume pointer: {pointer})"


def _write_resume_pointer(board: str, shaped: str, worktree: str | None, cwd: str | None, started: float,
                          deadline_s: float, where: str) -> str:
    """RDR-253 Step 6: the one ``resume-pointer`` entry in identity scratch (see ``_resume_pointer``), written after the
    checkpoint is on disk so nothing it does can cost the checkpoint. *started* is the hook's own start (monotonic) and
    *deadline_s* the second the pointer must be done by: it gets what is left of that, never more than its own budget,
    and is skipped when under two seconds remain. Returns what happened, for the probe line."""
    try:
        elapsed = time.monotonic() - started
        if elapsed > deadline_s - 2.0:
            _log("INFO", f"{where}: resume pointer outcome=skipped: {elapsed:.0f} s into the hook")
            return f"skipped ({elapsed:.0f} s into the hook)"
        rows = [ln.strip() for ln in _in_progress_section(shaped).splitlines() if _BD_ROW_RE.match(ln)]
        line = _resume_pointer.compose(board, rows, worktree)
        if line is None:
            return "none (nothing to point at)"
        budget = min(_resume_pointer.BUDGET_S, deadline_s - elapsed)
        return _resume_pointer.write(line, _run_nx, cwd, _log, budget, where)
    except Exception as exc:  # noqa: BLE001 -- never veto a compaction over the pointer
        _log("WARNING", f"{where}: resume pointer: {type(exc).__name__}: {exc}")
        return "failed"


def run_end(payload: dict) -> str:
    """SessionEnd (reason ``clear``): leave the resume pointer for a ``/clear`` in a session that never compacted.
    No checkpoint file and no continuation call: SessionEnd has seconds, so this reads the board and writes the line."""
    session_id = _session_id(payload)
    if session_id is None:
        _log("WARNING", "end: the payload carried no usable session id; nothing written")
        return "skipped: no usable session id"
    reason = payload.get("reason")
    if reason != "clear":
        return f"skipped: reason {_token(reason)}"
    started = time.monotonic()
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    name = _session_name(session_id)
    identity = _identity_lookup.lookup(session_id, _config_dir())[0] if _identity_lookup is not None else ""
    _title, board, _how, _error = _board_entry(session_id, name, cwd, _BOARD_TIMEOUT_S, identity)
    worktree, _others = _session_worktrees(name, cwd, board)
    return f"resume pointer: {_write_resume_pointer(board, '', worktree, cwd or worktree, started, _END_DEADLINE_S, 'end')}"


def run_post(payload: dict) -> str:
    """Append the summary. Returns the outcome the probe line reports."""
    session_id = _session_id(payload)
    if session_id is None:
        _log("WARNING", "post: the payload carried no usable session id; nothing written")
        return "skipped: no usable session id"
    summary = str(payload.get("compact_summary") or "")
    directory = _checkpoint_dir()
    path = directory / f"{session_id}.md"
    try:
        existing: str | None = path.read_text(encoding="utf-8")
    except OSError:
        existing = None
    except ValueError as exc:  # undecodable: not this compaction's checkpoint; archived below
        _log("WARNING", f"post: {path} is not valid UTF-8 ({exc}); archiving it")
        existing = ""
    stub = False
    if existing is None or _written_age(existing) is None or _summarized(existing):
        # Pre did not run for this compaction (killed at its timeout, a cold start, an error
        # before the write): whatever is here is an earlier compaction's state and must not be
        # appended to or refreshed, or inject would pass it as current. Pairing is by use, not
        # age: a deferred summary's post may run hours after its pre (nexus-702gy).
        if existing is not None:
            _archive_and_prune(directory, session_id, time.time())
        _log("WARNING", f"post: no unused pre-compaction checkpoint for session {session_id} "
                        f"({'an older one was archived' if existing is not None else 'none exists'}); "
                        "writing a stub, for which inject emits only the no-restore notice")
        existing = f"# Compaction checkpoint\n\n- session: {session_id}\n\n{_STUB_BODY}\n"
        stub = True
    stamp = _now().isoformat(timespec="seconds")
    # A lone surrogate in the payload would make the UTF-8 write raise and lose the summary.
    summary = summary.encode("utf-8", "replace").decode("utf-8")
    _write_atomic(path, f"{existing.rstrip()}\n\n{_SUMMARY_HEADING} ({stamp})\n\n{summary.strip()}\n")

    name = None
    for line in existing.splitlines():
        if line.startswith(_NAME_LINE):
            name = line[len(_NAME_LINE):].strip()
            break
    pointers: list[str] = [str(path), "compact-checkpoints"]
    if name:
        pointers.append(name)
    board_heading = re.search(rf"(?m)^## Threads board entry \({_BOARD_PROJECT}/(.+)\)$", existing)
    if board_heading and board_heading.group(1) != name:
        pointers.append(board_heading.group(1))
    beads = _inflight_bead_ids(existing)
    pointers.extend(sorted(beads))
    if not any(p and p in summary for p in pointers):
        # INFO, not a warning: Desktop's summaries never name them, the model's text is not ours to
        # control, and nothing acts on the line (inject's footer already gives the path; nexus-3lcda).
        _log("INFO", f"post: the compact summary for session {session_id} names none of its threads board "
                     f"title, its checkpoint path ({path}) or its in-flight beads; the checkpoint is the record")
    return "wrote stub" if stub else "appended summary"


def _inflight_bead_ids(existing: str) -> "set[str]":
    """The bead ids of any repo's prefix the checkpoint names: the ``bd list`` rows of its in-progress section (exact), else the
    ids on the board entry's ``ref:`` lines. A ``ref:`` line is free text, so there an id must have a digit in its suffix, as
    bd's base-36 ids do (``labrun-56v``, ``nexus-6pfgb.27``): ``long-running``, ``client-side`` and ``read-only`` are not ids.
    An id made only of letters is read from a bd row alone. No prefix is assumed."""
    rows = (_BD_ROW_RE.match(ln) for ln in _in_progress_section(existing).splitlines())
    ids = {m.group(1) for m in rows if m}
    if ids:
        return ids
    refs = "\n".join(ln for ln in existing.splitlines() if re.match(r"^\s*ref:", ln))
    return {m.group(0) for m in _REF_ID_RE.finditer(refs) if re.search(r"\d", m.group(0).rsplit("-", 1)[-1].split(".", 1)[0])}


def _in_progress_section(text: str) -> str:
    match = re.search(r"^### In-progress beads\n(.*?)(?=^#{2,3} |\Z)", text, re.M | re.S)
    return match.group(1) if match else ""


def _split_sections(text: str) -> list[str]:
    """Split on ``## `` and ``### `` heading lines, each piece keeping its heading."""
    pieces = re.split(r"(?m)^(?=#{2,3} )", text)
    return [p for p in pieces if p]


def _fit(body: str, footer: str) -> str:
    def size(t: str) -> int:
        return len((t + footer).encode("utf-8"))

    if size(body) <= _INJECT_CAP_BYTES:
        return body + footer
    pieces = _split_sections(body)
    for prefix in _DROP_FIRST:
        for i, piece in enumerate(pieces):
            if piece.startswith(prefix):
                heading = piece.split("\n", 1)[0]
                pieces[i] = f"{heading}\n[omitted for size; the full file has it]\n\n"
        if size("".join(pieces)) <= _INJECT_CAP_BYTES:
            return "".join(pieces) + footer
    marker = "\n[truncated for size; the full file has the rest]\n"
    room = _INJECT_CAP_BYTES - len((marker + footer).encode("utf-8"))
    joined = "".join(pieces).encode("utf-8")[: max(room, 0)].decode("utf-8", "ignore")
    return joined + marker + footer


def _age_label(age: float) -> str:
    if age < 90:
        return "under a minute"
    minutes = round(age / 60)
    if minutes < 90:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def _emit_context(context: str) -> None:
    sys.stdout.write(json.dumps(
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    ) + "\n")
    sys.stdout.flush()


def _no_restore_notice(session_id: str, *, board: bool = True, beads: bool = True) -> str:
    """The context a compact start gets when there is no checkpoint to restore (nexus-2v7da).

    Without it the resumed session cannot tell "nothing was lost" from "nothing was saved". A few
    hundred bytes, far under ``_INJECT_CAP_BYTES``; it names where the state lives instead: the threads board
    entry only with *board*, and ``bd list`` only with *beads* (S2-2); the default is the full text.
    """
    look = ["git status", "the branch", *(["`bd list --status=in_progress`"] if beads else [])]
    where = (
        "read your threads board entry (project threads: the entry "
        "whose `identity:` line names your identity, `nx identity show` prints it; else the one titled "
        f"with your session name, or whose `session:` line is `{session_id}`), then check "
        if board else "check "
    )
    return (
        "The conexus PreCompact hook has no working-state checkpoint for this compaction (its pre step "
        "did not run or failed), so nothing is restored here and the compact summary is all you have. "
        f"Recover your state before acting on it: {where}{_join(look)}.\n\n"
        f"{_resume_directive(board, beads)}\n"
    )


def _written_just_now(sidecar: Path) -> bool:
    """True when *sidecar* was written within ``_DUPLICATE_FIRE_S``: this compaction's own inject wrote it."""
    try:
        age = time.time() - sidecar.stat().st_mtime
    except OSError:
        return False
    return -2.0 <= age < _DUPLICATE_FIRE_S  # 2 s of filesystem timestamp slack, not _SKEW_S


def run_inject(payload: dict) -> str:
    """Print the checkpoint as context. Returns the outcome the probe line reports."""
    session_id = _session_id(payload)
    if session_id is None:
        return "skipped: no usable session id"
    path = _checkpoint_dir() / f"{session_id}.md"
    compact = payload.get("source") == "compact"

    def notice() -> str:
        # no checkpoint to read: inject makes no `nx` call and no setting says a project keeps a board, so the board is not
        # named (`_board_known` answers False without a checkpoint); `bd list` is named only where `.beads/` exists
        return _no_restore_notice(session_id, board=_board_known(None, payload), beads=_has_beads(payload))

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if compact:
            # Live, inject runs before post, so a compaction whose pre did not run has no stub yet:
            # the file is simply absent. Only a start that says it is a compact one is told.
            _emit_context(notice())
            return "emitted: no restore (no checkpoint file)"
        return "skipped: no checkpoint file"
    except OSError as exc:
        # A checkpoint that exists but cannot be read (permissions, a directory in its place) is not
        # "no checkpoint": the notice would say something false. Log it and stay silent.
        _log("WARNING", f"inject: {path} could not be read ({exc}); nothing injected")
        return "skipped: checkpoint unreadable"
    except ValueError as exc:
        _log("WARNING", f"inject: {path} is not valid UTF-8 ({exc}); nothing injected")
        return "skipped: checkpoint is not valid UTF-8"
    age = _written_age(text)
    if age is None and compact and _STUB_BODY in text and _written_stamp(text) is None:
        # post wrote a stub: pre did not run for this compaction. No sidecar: there is no stamp to
        # record, and a later compaction whose pre also failed is owed the same notice.
        _log("INFO", f"inject: {path} is a stub (no pre-compaction checkpoint for this compaction); "
                     "emitting the no-restore notice")
        _emit_context(notice())
        return "emitted: no restore (stub)"
    if age is None:
        if compact:
            # An earlier compaction's checkpoint older than seven days: pre did not run for this one.
            _log("INFO", f"inject: {path} has no usable written: stamp (older than {_MAX_AGE_S / 3600:.0f} h, "
                         "or missing); emitting the no-restore notice")
            _emit_context(notice())
            return "emitted: no restore (no usable written: stamp)"
        _log("INFO", f"inject: {path} has no usable written: stamp (older than {_MAX_AGE_S / 3600:.0f} h, "
                     "or missing); nothing injected")
        return "skipped: no usable written: stamp"
    written = _written_stamp(text)
    sidecar = path.with_name(f"{session_id}{_INJECTED_SUFFIX}")
    try:
        last = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        last = ""
    except ValueError as exc:  # garbage reads as "not injected": fail toward restoring
        _log("WARNING", f"inject: {sidecar} is not valid UTF-8 ({exc}); treating {path} as not injected")
        last = ""
    if written is not None and last == written:
        if compact and not _written_just_now(sidecar):
            # Live, inject runs before post: a compaction whose pre failed finds the PREVIOUS
            # compaction's checkpoint, which an earlier inject already used. The sidecar proves it
            # belongs to an earlier compaction, so the session is told there is nothing to restore.
            _log("INFO", f"inject: {path} (written {written}) was already injected by an earlier compaction; "
                         "emitting the no-restore notice")
            _emit_context(notice())
            return "emitted: no restore (already injected)"
        _log("INFO", f"inject: {path} (written {written}) was already injected"
                     f"{' moments ago, by this compaction' if compact else ' by an earlier compaction'}; "
                     "nothing injected")
        return "skipped: already injected"
    trigger_match = _TRIGGER_RE.search(text.split("\n## ", 1)[0])
    trigger = trigger_match.group(1) if trigger_match else "unknown"
    # The compact summary is already in the new context; the injection is the state that
    # was written down before it.
    summary_match = _SUMMARY_RE.search(text)
    body = text[: summary_match.start()] if summary_match else text
    body = body.rstrip() + "\n\n"
    board, beads = _board_known(body, payload), _has_beads(payload)
    lead = f"The conexus PreCompact hook wrote this working-state checkpoint {_age_label(age)} ago (trigger {trigger})"
    if age < _STALE_NOTE_S:
        lead += ", just before this session was compacted."
    else:
        if payload.get("precomputed") is True:
            # The payload marked the summary precomputed: it was prepared while the session was
            # idle, after pre ran, so an old checkpoint is no evidence of a failed pre (nexus-3lcda).
            lead += (". This compaction's summary was prepared while the session was idle, after the "
                     f"checkpoint was taken. The state may have changed since: check {_checked_places(board, beads)} "
                     "before acting on it.")
        else:
            # Only the age is known: a failure is not inferred from it (nexus-702gy, nexus-mtl98,
            # nexus-3lcda).
            lead += (". The state may have changed since it was written, and the checkpoint may "
                     f"predate this compaction: check {_checked_places(board, beads)} before acting on it.")
    directive = f"{_resume_directive(board, beads)}\n\n" if compact else ""
    intro = (f"{lead} The state lives in {_state_places(board, beads)}, "
             f"not in the summary.\n\n{directive}")
    footer = f"Full checkpoint (with the compact summary): {path}\n"
    context = _fit(intro + body, footer)
    _emit_context(context)
    # Record it in the sidecar, never the checkpoint (post may be rewriting that one), so a
    # later compaction whose pre did not run cannot inject it again.
    if written is not None:
        try:
            _write_atomic(sidecar, written + "\n")
        except OSError as exc:
            _log("WARNING", f"inject: could not record {path} as injected in {sidecar}: {exc}")
    return "emitted"


_MODES = {"pre": run_pre, "post": run_post, "inject": run_inject, "end": run_end}


def _one_line(value: object, limit: int = 120) -> str:
    """*value* as a single printable line of at most *limit* characters, so it cannot forge a log line."""
    text = " ".join(str(value).split())[:limit]
    return "".join(c if c.isprintable() else "_" for c in text)


def _token(value: object, limit: int = 32) -> str:
    """*value* as one log token: no whitespace, no brackets or commas; ``-`` when empty or absent."""
    cleaned = re.sub(r"[^\w.:@/+=-]", "_", str(value)[:limit]) if value is not None else ""
    return cleaned or "-"


def _probe(mode: str, payload: dict, outcome: object) -> None:
    """One INFO line per verb run: what fired, with which payload keys, and what the verb did.

    Desktop's compaction hooks were never observed directly (nexus-3lcda); this line shows whether
    its payload carries ``source`` / ``trigger`` and ``precomputed``. Every key is logged by name;
    a value is logged only for ``hook_event_name``, ``source``, ``trigger`` and ``precomputed``, and only when it is a str or a bool.
    Never the summary, ``cwd`` or any other payload text.
    """
    keys = ",".join(_token(k, 40) for k in sorted(payload, key=str)[:40])

    def value(key: str) -> str:
        raw = payload.get(key)
        return _token(raw) if isinstance(raw, (str, bool)) else "-"

    extra = f" precomputed={value('precomputed')}" if "precomputed" in payload else ""
    _log("INFO", f"probe verb={mode} event={value('hook_event_name')} "
                 f"source={value('source')} trigger={value('trigger')} "
                 f"keys=[{keys}]{extra} outcome={_one_line(outcome)}")


def main(argv: list[str] | None = None) -> int:
    """Always 0. See the module docstring: a compaction hook never vetoes."""
    args = sys.argv[1:] if argv is None else argv
    mode = args[0] if args else ""
    try:
        _load_siblings()
        handler = _MODES.get(mode)
        if handler is None:
            _log("WARNING", f"unknown mode {mode!r}; expected pre, post, inject or end")
            return 0
        payload = _read_payload()
        if _from_subagent(payload):
            _log("INFO", f"{mode}: the payload carries agent_id (a hook fired inside a subagent or "
                         "teammate); nothing done, so the parent's checkpoint and restore are not touched")
            return 0
        outcome = handler(payload) or "done"
        # inject runs on every SessionStart and is a no-op unless the source is compact; a no-op leaves
        # no probe line, so a plain start writes nothing (tests/hooks/test_nx_launch.py, no-CLI pin).
        # end runs on a SessionEnd whose matcher is clear: any other reason is a no-op and leaves no probe line either.
        quiet = (mode == "inject" and payload.get("source") != "compact") or (mode == "end" and payload.get("reason") != "clear")
        if not quiet:
            _probe(mode, payload, outcome)
    except BaseException as exc:  # noqa: BLE001 -- the no-veto contract is the reason
        _log("ERROR", f"{mode}: unexpected {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
