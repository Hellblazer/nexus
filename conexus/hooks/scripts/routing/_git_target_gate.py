# SPDX-License-Identifier: AGPL-3.0-or-later
"""The guard's call into the ``target`` rule (RDR-260 Decision 2): trigger, verdict, escape, oracle, deny.

``subagent_git_write_requires_orchestrator.body`` calls :func:`run` under ``target`` and ``strict``, and :func:`trigger`
to decide whether the committed settings copy is worth reading. A deny exits through ``lib.deny``; a return means the
rule found nothing. Under ``target`` the soak oracle runs after the verdict and the old scan's text-only verdict is
logged beside it (it never denies and never raises). Every line written here carries the effective mode.
Stdlib only.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any, Callable

import _git_target as G
from _git_target_resolver import Budget, GitResolver, TOTAL_BUDGET_S, windows_budget

#: The hook's single deadline, measured from the guard's start: the registration times out at 5 seconds.
DEADLINE_S = 4.0

#: The ``# routing-allow: <reason>`` escape. It NEVER overrides the rows in ``ESCAPE_NEVER``: the seatbelt has no escape, so
#: ``target`` (a deny-superset of it) cannot have one for its rows, and a failure path stays closed. Whether it overrides
#: every other row waits on Sam's ruling (nexus-h0krx.1 review, 2026-11-29): flip this one switch to end it. The case table
#: and ``tests/test_git_target_unit.py`` pin both rulings.
ESCAPE_OVERRIDES_OTHER_ROWS = True
ESCAPE_NEVER: frozenset[str] = frozenset({"B1", "FAIL"})

#: Text only: a git, gh or hub word, or an expansion as a command word (the shapes of a hidden command).
_GIT_TRIGGER_RE = re.compile(
    r"(?<![\w.\-])(?:[^\s'\"`;|&()<>=]*/)?(?:git|gh|hub)(?:\.exe)?(?![\w.\-/])|(?:^|[;&|(\s])\$\{?\w+\}?\s+[a-z][a-z-]+",
    re.I,
)


def trigger(command: str) -> bool:
    """Does *command* have the text of a git, gh or hub command, or of a hidden one."""
    return _GIT_TRIGGER_RE.search(command) is not None


def escape_applies(row: str) -> bool:
    return ESCAPE_OVERRIDES_OTHER_ROWS and row not in ESCAPE_NEVER


def gate(
    payload: "dict[str, Any]", command: str, mode: str, lib: Any, t0: float,
    legacy: "Callable[[], bool] | None" = None, forced_clause: "Callable[[], str | None] | None" = None,
) -> None:
    cwd = str(payload.get("cwd") or "") or os.environ.get("CLAUDE_PROJECT_DIR", "")
    total = windows_budget() if os.name == "nt" else TOTAL_BUDGET_S
    # The hook has one deadline, measured from its start: the settings reads before this call (a HEAD read has its own
    # timeout) have already spent some of it, and the rule takes at most what is left.
    total = min(total, max(0.3, DEADLINE_S - (time.monotonic() - t0) - 0.3))
    resolver = GitResolver([os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd], Budget(total))
    v = G.verdict(command, cwd, payload, resolver=resolver, budget_s=total)

    def log(outcome: str, detail: str = "") -> None:
        lib.log_routing_event(rule="subagent_git_write_requires_orchestrator", outcome=outcome, tool_name="Bash",
                              command_fragment=command, escape_reason=detail)

    if mode == "target":
        try:
            import _git_target_oracle as O  # noqa: PLC0415

            if G.verdict_relevant(command):
                verdict_text = None
                if legacy is not None:
                    try:
                        verdict_text = "deny" if legacy() else "allow"
                    except BaseException:  # noqa: BLE001 -- reference only
                        verdict_text = None
                O.observe(payload, command, resolver, DEADLINE_S - (time.monotonic() - t0), verdict_text, log)
        except BaseException:  # noqa: BLE001
            pass
    if v is None:
        return
    if lib.should_skip_for_reason(command) and escape_applies(v.row):
        log(f"{mode}:target_escape_{v.row}", lib.extract_escape_reason(command))
        if mode == "target":
            lib.pass_through()
        return
    log(f"{mode}:target_deny_{v.row}", v.reason)
    clause = None
    if forced_clause is not None and time.monotonic() - t0 < DEADLINE_S - 1.0:  # a strict that only a file that could not be read forced says so (RDR-259 Decision 4)
        try:
            clause = forced_clause()
        except BaseException:  # noqa: BLE001
            clause = None
    message = v.message
    if clause:  # no deny is over 400 bytes (RDR-260): the clause takes what room the row's own text leaves
        room = 400 - len(message.encode("utf-8")) - 4
        if room >= 40:
            message += " (" + clause.encode("utf-8")[:room].decode("utf-8", "ignore") + ")"
    lib.deny(message, summary=f"subagent git command denied by the target rule ({v.row}: {v.reason}).")

