# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The ``codex-git-guard`` hook verb: the subagent Git guard under Codex (RDR-268 Gap 2, nexus-e7rm4).

Codex runs a ``PreToolUse`` hook before a shell command, and a delegated child's call carries ``agent_id`` and ``agent_type``
(the hook input schema, ``tests/fixtures/codex_hooks/pre-tool-use.command.input.schema.json``; observed live in
tests/test_codex_git_guard_live.py). The Claude plugin's guard, ``subagent_git_write_requires_orchestrator.py``, already keys on
that one field: no ``agent_id`` is the parent thread and passes, and a child's Git write to a primary checkout, or its push, is
denied by the rules the project's ``.nexus/project.json`` (and the user's own settings) select. This verb runs that script
unchanged, as a child process with the payload on stdin, and returns its stdout. ``nx-hook`` then turns the answer into what
Codex accepts (:mod:`nexus._hook_runtime.codex_adapter`: the guard's deny carries a ``reason`` key Codex refuses, and Codex
runs a command whose hook output it refuses, 268-research-20). There is no second copy of the rules.

The script travels in the wheel (``nexus/_resources/hook-scripts``, a build-time mapping of ``conexus/hooks/scripts``), so
the rules always match the installed CLI and a Codex install needs nothing from the Claude plugin. The location is a constant
and never read from the environment: a repository's own settings can set variables, and none may redirect a guard.

FAILURE. Codex runs the command when a PreToolUse hook exits non-zero, times out, is killed, or prints nothing or text that is
not JSON (observed against 0.179.0-alpha.5.1, tests/test_codex_git_guard_live.py); only a parsed deny, or exit 2 with a message
on stderr, blocks it. ``nx-hook`` exits 0 for every verb, so this guard fails open as every hook of this package does. What it
adds is a ``systemMessage`` saying that the guard did not run (script missing, exit non-zero, no answer within
:data:`GUARD_TIMEOUT_S`, output that is not an object), so a broken guard is not silent. A guard that ran and found nothing to
deny prints nothing.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from nexus._hook_runtime._io import HookResult

#: The rule script, relative to the wheel's hook-scripts directory.
RULE_SCRIPT: tuple[str, ...] = ("routing", "subagent_git_write_requires_orchestrator.py")
#: Longer than the Claude registration's 5 s: the first call of a session pays this process's start and the script's imports.
GUARD_TIMEOUT_S: float = 8.0
#: The shape of the notice when the guard could not decide.
NOT_RUN: str = "The conexus Git guard did not run ({why}); this shell command was not checked against the subagent Git rules."


def scripts_dir() -> Path:
    """Where the wheel carries the plugin's hook scripts (a symlink to ``conexus/hooks/scripts`` in an editable install)."""
    import nexus  # noqa: PLC0415 -- the package is already imported; this reads its location

    return Path(nexus.__file__).resolve().parent / "_resources" / "hook-scripts"


def _command(script: Path) -> list[str]:
    """The argv that runs *script*: this interpreter, which the wheel's own floor makes at least the script's 3.12."""
    return [sys.executable, str(script)]


def _not_run(why: str) -> HookResult:
    return HookResult(stdout=json.dumps({"systemMessage": NOT_RUN.format(why=why)}))


def run(payload: dict | None) -> HookResult:
    if not isinstance(payload, dict):
        return HookResult(stdout=None)
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 -- deferred: a hook that never spawns does not pay for it
    from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415

    script = scripts_dir().joinpath(*RULE_SCRIPT)
    if not script.is_file():
        return _not_run("its script is not in this install")
    try:
        done = run_bounded(argv_off_cwd(_command(script)), timeout=GUARD_TIMEOUT_S, input=json.dumps(payload), cwd=script.parent)
    except subprocess.TimeoutExpired:
        return _not_run(f"no answer within {GUARD_TIMEOUT_S:g} s")
    except OSError as exc:
        return _not_run(type(exc).__name__)
    if done.returncode != 0:
        return _not_run(f"exit {done.returncode}")
    out = (done.stdout or "").strip()
    if not out:
        return HookResult(stdout=None)
    try:
        ok = isinstance(json.loads(out), dict)
    except ValueError:
        ok = False
    return HookResult(stdout=out) if ok else _not_run("it printed no JSON object")
