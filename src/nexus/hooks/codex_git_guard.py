# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The ``codex-git-guard`` hook verb: the subagent Git guard under Codex (RDR-268 Gap 2, nexus-e7rm4).

Codex runs a ``PreToolUse`` hook before a shell command, and a delegated child's call carries ``agent_id`` and ``agent_type``
(the hook input schema, ``tests/fixtures/codex_hooks/pre-tool-use.command.input.schema.json``; observed live in
tests/test_codex_git_guard_live.py). The Claude plugin's guard, ``subagent_git_write_requires_orchestrator.py``, keys on that one
field: no ``agent_id`` is the parent thread and passes. For a child it denies the Git forms that cannot be undone (force pushes,
``branch -D``, discarding uncommitted work and the like) and passes a plain commit, add and push, as it does for a Claude subagent.
This verb runs that script unchanged, as a child process with the payload on stdin, and returns its stdout. ``nx-hook`` then turns
the answer into what Codex accepts (:mod:`nexus._hook_runtime.codex_adapter`: the guard's deny carries a ``reason`` key Codex
refuses, and Codex runs a command whose hook output it refuses, 268-research-20). There is no second copy of the rules.

A parent's call is answered before anything is started: :func:`is_child` is the script's own test, copied here so that the
common call (the parent thread's) costs no process, and a test sends every shape of ``agent_id`` to both and fails if they differ.

The script travels in the wheel (``nexus/_resources/hook-scripts``, a build-time mapping of ``conexus/hooks/scripts``), so
the rules always match the installed CLI and a Codex install needs nothing from the Claude plugin. The location is a constant
and never read from the environment: a repository's own settings can set variables, and none may redirect a guard.

FAILURE. Codex runs the command when a PreToolUse hook exits non-zero, times out, is killed, or prints nothing or text that is
not JSON (observed against 0.179.0-alpha.5.1, tests/test_codex_git_guard_live.py); only a parsed deny, or exit 2 with a message
on stderr, blocks it. ``nx-hook`` exits 0 for every verb, so this guard fails open as every hook of this package does. What it
adds, for a child's call, is a ``systemMessage`` saying that the guard did not run (script missing, exit non-zero, no answer within
:data:`GUARD_TIMEOUT_S`, output that is not an object). A guard that ran and found nothing to deny prints nothing. A hook Codex does
not run at all (not trusted, ``nx-hook`` not on its ``PATH``) prints nothing, because nothing of ours runs. The script itself exits 0
silently when its rules fail to load and notes the error in ``hook.log``.

TIME. Codex ends the hook at its registered timeout (15 s) and runs the command, so the whole call has to finish before that. A hung
script is killed at :data:`GUARD_TIMEOUT_S`, with the git process it started (they share a process group), and ``run_bounded`` then reaps
it for up to its own ``REAP_TIMEOUT_S``; the two and the start of this process add up to less than the registration's timeout
(tests/hooks/test_codex_git_guard.py). What hitting the limit costs: the call is answered with the notice and no verdict, so the
command is not checked at all. A slow first git probe, which the state rules make for ``checkout --``, ``reset --hard`` and the like,
also leaves every later command on the same line unchecked, a force push after it included, because the script is killed before it
reads them.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from nexus._hook_runtime._io import HookResult

#: The rule script, relative to the wheel's hook-scripts directory.
RULE_SCRIPT: tuple[str, ...] = ("routing", "subagent_git_write_requires_orchestrator.py")
#: Longer than the script's own 5 s limit on one git probe, so a slow probe fails open inside the script (the command passes, the error is
#: noted) before this limit is reached. With the 5 s the helper allows for reaping a killed script it stays under the registration's 15 s,
#: with a second for this process to start.
GUARD_TIMEOUT_S: float = 8.0
#: The shape of the notice when the guard could not decide.
NOT_RUN: str = "The conexus Git guard did not run ({why}); this shell command was not checked against the subagent Git rules."


def scripts_dir() -> Path:
    """Where the wheel carries the plugin's hook scripts (a symlink to ``conexus/hooks/scripts`` in an editable install)."""
    import nexus  # noqa: PLC0415 -- the package is already imported; this reads its location

    return Path(nexus.__file__).resolve().parent / "_resources" / "hook-scripts"


def _command(script: Path) -> list[str]:
    """The argv that runs *script*: this interpreter (a console one on Windows, which can write the answer), which the wheel's own
    floor makes at least the script's 3.12."""
    from nexus.util.nx_argv import _platform, console_python  # noqa: PLC0415 -- deferred with the spawn: a parent's call does not pay for it

    return [console_python(sys.executable) if _platform() == "win32" else sys.executable, str(script)]


def is_child(payload: dict) -> bool:
    """Whether the rule script treats this call as a delegated agent's: its own test, ``str(payload.get("agent_id") or "")``."""
    return bool(str(payload.get("agent_id") or ""))


def _not_run(why: str) -> HookResult:
    return HookResult(stdout=json.dumps({"systemMessage": NOT_RUN.format(why=why)}))


def run(payload: dict | None) -> HookResult:
    if not isinstance(payload, dict) or not is_child(payload):
        return HookResult(stdout=None)
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 -- deferred: a parent's call never spawns, so it does not pay for it
    from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415 -- deferred for the same reason

    script = scripts_dir().joinpath(*RULE_SCRIPT)
    if not script.is_file():
        return _not_run("its script is not in this install")
    try:
        done = run_bounded(argv_off_cwd(_command(script)), timeout=GUARD_TIMEOUT_S, input=json.dumps(payload))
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
