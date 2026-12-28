# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The ``session-start`` hook verb (RDR-215 MVV port B, bead nexus-q02nx.5).

This is the first real port onto the command tier's dispatch mechanism
(``nexus._hook_runtime.entry``, bead nexus-q02nx.2): the SessionStart entry that
already reads a JSON stdin payload today, via ``nexus.commands.hook``'s
Click verb (``nx hook session-start``). RDR-215 Approach item 4 ("one
implementation, two entries") applies here in its narrowest form -- this
module's :func:`run` is what a future ``hook_session_start`` tool-tier
registration would call too, though ``SessionStart`` never reaches the tool
tier at all (Approach item 1: it fires before any MCP server is
guaranteed connected), so today only ``nx-hook`` calls it.

**Payload contract (T2 ``nexus_rdr/215-hook-contract-map``, "Registration
pattern" section).** ``session-start`` is the only hook this epic ports that
reads BOTH ``session_id`` and ``source`` out of one stdin payload -- a
stream can only be read once (nexus-d76vc). Unlike the Click verb, this
module does not read stdin itself: ``nexus._hook_runtime.entry.main`` already calls
:func:`nexus._hook_runtime._io.read_payload` before dispatching to :func:`run`, and
that reader's TTY-aware/empty/malformed contract is byte-for-byte the same
one ``nexus.commands.hook._read_stdin_payload`` implements (both were built
against the same nexus-rv2x repro) -- so ``run`` here only has to do the
same field extraction ``session_start_cmd`` performs on the dict it gets.

**Wired since bead ``nexus-q02nx.22``**, which completed RDR-215 Approach
item 6: ``conexus/hooks/hooks.json`` declares this as
``{"command": "nx-hook", "args": ["session-start"]}``, replacing the shell
string ``nx hook session-start``. Bead ``nexus-q02nx.6`` had already fired
it live through a purpose-built ``hooks.json`` in an isolated HOME, and
``nexus-3z8vb`` -- the blocker on this re-declaration, an ``nx-hook`` shim
that resolves but cannot exec, which would have disabled this silently --
is closed. The declaration is INERT until the next plugin cut, because
``marketplace.json`` pins ``source.ref`` to a release tag; see
``conexus/PENDING_RELEASE.md``. The ``nx hook session-start`` CLI verb
itself is untouched and still works.

No caller branches on this verb's exit code (RDR-215 Contracts);
``entry.main`` forces 0 for every verb.
"""
from __future__ import annotations

from nexus import hooks
from nexus._hook_runtime._io import HookResult, configure_hook_logging
from nexus.hooks.session_start_runs import StartWatch


def run(payload: dict | None) -> HookResult:
    """Run the SessionStart hook from an already-parsed stdin *payload*.

    Mirrors ``nexus.commands.hook.session_start_cmd``'s field extraction
    exactly (same ``isinstance`` guards, same two fields, same call), so the
    two entries produce identical output for identical input -- the parity
    the bead's own verification step drives with a real payload on stdin
    through both ``nx-hook session-start`` and ``nx hook session-start``.
    """
    # nexus.hooks logs through a module-scope ``structlog.get_logger()`` this
    # verb does not own, and an unconfigured structlog writes to stdout. This
    # verb already pays for structlog by importing nexus.hooks at all, so the
    # sink is free here -- unlike in nx-hook's main(), where it charged every
    # stdlib-only verb the same 0.06 s (nexus-br31l).
    configure_hook_logging()

    session_id: str | None = None
    source: str | None = None
    if payload is not None:
        sid = payload.get("session_id")
        session_id = sid if isinstance(sid, str) and sid else None
        src = payload.get("source")
        source = src if isinstance(src, str) and src else None
    # nexus-fban1: before the slow parts, write this run's marker and look for starts that did not finish.
    watch = StartWatch.begin(session_id=session_id, source=source)
    try:
        output = hooks.session_start(claude_session_id=session_id, source=source)
        output = watch.with_report(with_handoff(with_resume(with_curation(output, payload), payload), payload))
    except Exception:
        watch.crashed()  # it printed nothing: the marker stays, tagged
        raise
    # An interrupt or exit (how a signal can surface) reaches neither line: the marker stays too.
    watch.finish()
    return HookResult(stdout=output)


def with_curation(output: str | None, payload: dict | None) -> str | None:
    """RDR-238 Phase 3 Step 1 (nexus-qo7ie.16): the memory curation line rides this verb, so it
    costs no hooks.json entry and no process. At most one line, nothing when clean, and nothing
    it does (an import failure included) can cost the guidance above it."""
    try:
        from nexus.hooks.memory_curation_check import with_curation_line  # noqa: PLC0415 -- guarded so a broken check never costs the guidance

        return with_curation_line(output, payload)
    except Exception:  # noqa: BLE001 -- see the docstring
        return output


def with_resume(output: str | None, payload: dict | None) -> str | None:
    """RDR-253 Step 6 part 2: the one resume-pointer line, for a ``clear`` or ``resume`` start only. Rides this verb like
    the curation line, so it adds no hooks.json entry and no process; nothing it does can cost the guidance above it."""
    try:
        from nexus.hooks.resume_line import with_resume_line  # noqa: PLC0415 -- guarded so a broken read never costs the guidance

        return with_resume_line(output, payload)
    except Exception:  # noqa: BLE001 -- see the docstring
        return output


def with_handoff(output: str | None, payload: dict | None) -> str | None:
    """nexus-tkk8s.3: the one line of a fresh ``startup`` while a handoff waits for the identity just bound. It rides
    this verb because the bind has finished here; nothing it does can cost the guidance above it."""
    try:
        from nexus.hooks.continuation_verify import with_fresh_start_line  # noqa: PLC0415 -- guarded so a broken check never costs the guidance

        return with_fresh_start_line(output, payload)
    except Exception:  # noqa: BLE001 -- see the docstring
        return output
