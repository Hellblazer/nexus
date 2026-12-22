#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# PEP 723 metadata: `uv run` reads the interpreter floor from here, so no shell-
# special `>=` has to ride in hooks.json argv (nexus-efk2h). This script refuses
# Python 3.11 and older below.
# /// script
# requires-python = ">=3.12"
# ///
"""The subagent git guard: a subagent's Bash call is checked against ``_user_git_seatbelt``, a short list of git forms that
cannot be undone (force pushes, ``branch -D``, reflog and gc pruning, writes to hook paths and global git config, discarding
uncommitted work). Everything else passes: a subagent may commit, add, push, rebase and merge.

The PreToolUse payload carries ``agent_id`` only when the call comes from a subagent, so the main conversation is never
gated. This file is the hook's entry point and nothing else; the rules are in ``_user_git_seatbelt``. It reads no settings:
``subagent_git`` has one value, ``seatbelt``. The ``strict`` and ``target`` modes an earlier release had were removed
(RDR-260, nexus-h0krx.3).

A seatbelt that cannot be imported, or that raises, notes a hook error (``hook.log``, once per session) and passes the call:
a broken guard must not brick every agent's Bash. ``run_hook(fail_closed=False)`` does the same for a crash in the hook itself.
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

from typing import Any

# RDR-215 nexus-q02nx.21: hooks.json now launches this script with a bare
# `python3`, so PATH decides the interpreter. Put back the resolution
# `_run_python_hook.sh` used to perform, before anything that needs 3.12
# or `nexus` is imported. See _interpreter.py for what is at stake.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _interpreter  # noqa: E402 -- must follow the sys.path insert

_interpreter.reexec_if_needed()

sys.path.insert(0, os.path.dirname(__file__))
import _lib  # noqa: E402

try:
    from _audience import note_hook_error as _note_hook_error
except BaseException:  # noqa: BLE001
    def _note_hook_error(payload: object, what: str) -> None:
        return None
try:
    import _user_git_seatbelt
except BaseException:  # noqa: BLE001 -- the guard passes when its rules cannot load; see body()
    _user_git_seatbelt = None

RULE_NAME = "subagent_git_write_requires_orchestrator"


def _user_mode(payload: dict[str, Any], command: str) -> None:
    """The seatbelt: it denies, or returns when it has nothing to deny.

    Text-only forms deny in any cwd; git-state forms deny only when the checkout
    has something to lose. No telemetry is recorded for a user's repository.
    """
    if _user_git_seatbelt is None:
        _note_hook_error(payload, "user-mode seatbelt could not be imported")
        return
    cwd = str(payload.get("cwd") or "") or os.environ.get("CLAUDE_PROJECT_DIR", "")
    try:
        hit = _user_git_seatbelt.decide(command, cwd or None)
    except Exception as exc:  # noqa: BLE001 -- the seatbelt never wedges a user's Bash
        _note_hook_error(payload, f"user-mode seatbelt raised {type(exc).__name__}")
        hit = None
    if hit is None:
        return
    _lib.deny(
        _user_git_seatbelt.deny_text(hit),
        summary=f"subagent git {hit.label} stopped (cannot be undone).",
    )


def body(payload: dict[str, Any]) -> None:
    if not str(payload.get("agent_id") or ""):
        _lib.pass_through()  # main conversation: the rule targets subagents only

    command = _lib.get_bash_command(payload)
    if not command:
        _lib.pass_through()

    _user_mode(payload, command)  # a deny exits; a return means the seatbelt passes the command
    _lib.pass_through()


if __name__ == "__main__":
    _lib.run_hook(body, fail_closed=False, rule_name=RULE_NAME)
