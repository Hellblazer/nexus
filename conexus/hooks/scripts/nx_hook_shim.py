#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run ``nx-hook <verb>`` so an older installed CLI cannot block a session.

hooks.json ships with the plugin; ``nx-hook`` ships with the CLI, and a plugin
can update before its CLI does. ``nx-hook`` from conexus 7.55.0 through 7.57.x
exits 2 on a verb it does not register, and on ``UserPromptSubmit``,
``PreToolUse`` or ``PermissionRequest`` exit 2 BLOCKS: every prompt, Bash call
or tool call stops until the CLI catches up (nexus-t9klx, found by the 7.58.0
release battery). From 7.58.0 ``nx-hook`` fails open on an unknown verb itself,
but the CLIs already installed will not change, so any hooks.json entry naming a
verb one of them lacks goes through this shim instead
(tests/test_hooks_json_verb_release_floor.py enforces which).

The shim changes exactly one outcome. When ``nx-hook`` exits 2 AND its stderr is
the fail-closed releases' unknown-verb line, the shim notes the skip on stderr
and exits 0. Every other result passes through untouched, so a real verb that
denies with exit 2 still denies. When there is no ``nx-hook`` at all (a CLI
older than 7.55.0, or none), the shim also exits 0 with a note: a missing CLI
must not block a session either. The note is the launcher's line
(``_cli_lookup.missing_note``); it names no upgrade command, because with no CLI
there is nothing to upgrade (RDR-228). An ``nx-hook`` that is found and cannot start
(``_cli_lookup.cannot_start``: its interpreter is gone, as ``uv`` leaves it when it
prunes a Python, whether the script names it in a shebang or in the ``sh`` polyglot
``uv`` writes for a long install path) gets one line and exit 0 too, decided before
the start (nexus-sv2wx.20).

Standard library only, and no ``nexus`` import: it has to run under whatever
CLI is installed, including none. ``nx-hook`` is found by the lookup the
launcher uses (``_cli_lookup.resolve``, also standard library): the generation
layout, then a PATH-only lookup (``_exec_path.which_off_cwd``). It is spawned by
absolute path, because on Windows a bare name is searched in the current
directory first and a hook's cwd is the project (RDR-224 review finding A,
nexus-f9bgu.36). It sets no timeout of its own; the entry's
``timeout`` in hooks.json bounds the whole call. When that timeout, or anything
else, signals the shim with SIGTERM, SIGINT or SIGHUP (SIGHUP where the platform
has it; Windows does not), the shim terminates the
``nx-hook`` child before it exits, so the handler is not left running orphaned
(review finding, nexus-rcoze). A SIGKILL cannot be forwarded; the verbs bound
their own subprocess work.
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

import errno
import json
import re
import signal
import subprocess

# The launcher's lookup (RDR-228): the generation layout, then PATH alone (finding
# A, nexus-f9bgu.36). Never spawn a bare name, or a planted nx-hook.exe in the
# project's cwd runs as the hook's verdict on Windows.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _cli_lookup  # noqa: E402 -- must follow the sys.path insert

#: The start errors that mean the CLI cannot start (gone, not a directory on the way, not executable, not a
#: program the system runs), as against the machine's own trouble.
_CANNOT_START_ERRNOS: frozenset[int] = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.ENOEXEC})

#: What ``nx-hook`` prints for an unregistered verb in every release that exits
#: 2 on one (7.55.0 through 7.57.x), from ``main()`` in
#: ``src/nexus/_hook_runtime/entry.py`` at those tags. Pinned against the tag
#: text by tests/hooks/test_nx_hook_shim.py.
#: ``\r?``: on Windows ``nx-hook`` writes stderr in text mode, so the line ends
#: ``\r\n`` and a bare ``$`` (which matches only before ``\n``) missed it.
UNKNOWN_VERB_LINE = re.compile(
    r"^nx-hook: unknown verb '[^']*' -- no hook is registered under that name\r?$",
    re.MULTILINE,
)


def _compare_primary_at_stop(payload: bytes) -> None:
    """The soak oracle of the target rule (RDR-260 Phase 2): at a subagent's stop, compare the primary checkout with the
    snapshot the guard stored on the session's last git call. It runs only under ``subagent_git`` target (the oracle reads the
    setting), never denies and never raises; the stop hook's outcome is the verb's, as before."""
    try:
        sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "routing"))  # appended: never ahead of the stdlib or the CLI's modules
        import _git_target_oracle  # noqa: PLC0415 -- lazy: only a SubagentStop that reaches here pays for it

        _git_target_oracle.at_stop(json.loads(payload.decode("utf-8", errors="replace")))
    except BaseException:  # noqa: BLE001 -- the comparison never changes the shim's outcome
        return


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("nx_hook_shim: expected exactly one argument, the nx-hook verb\n")
        return 0
    verb = argv[0]
    payload = sys.stdin.buffer.read()
    if verb == "subagent-stop-t1-nudge":
        _compare_primary_at_stop(payload)
    exe = _cli_lookup.resolve("nx-hook")
    if exe is None:
        sys.stderr.write(_cli_lookup.missing_note("nx-hook", f"the {verb} hook"))
        return 0
    # Found, and the files say it cannot start (an interpreter uv pruned): decided
    # before the start, as the launcher does. A console script uv wrote as an sh
    # polyglot (an install path over 127 characters) STARTS, because the kernel runs
    # the shell, and then exits 126 or 127 at the shell's own exec; that code would be
    # passed through as the hook's verdict (nexus-sv2wx.20).
    reason = _cli_lookup.cannot_start(exe)
    if reason is not None:
        sys.stderr.write(_cli_lookup.cannot_start_note(exe, reason))
        return 0
    try:
        proc = subprocess.Popen(
            [exe, verb],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=_cli_lookup.project_dir(payload),
        )
    except OSError as exc:
        # Reaped between the lookup and the start, or a file the system will not execute: the CLI cannot
        # start, which is setup's to repair, so one line and exit 0. Anything else (no file descriptors, no
        # memory, a fork that failed) is the machine's trouble, not the install's, and surfaces as before.
        if exc.errno not in _CANNOT_START_ERRNOS:
            raise
        sys.stderr.write(_cli_lookup.cannot_start_note(exe, str(exc)))
        return 0

    def _forward(signum: int, _frame: object) -> None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        sys.exit(128 + signum)

    # SIGHUP does not exist on Windows (nexus-efk2h); forward what the platform has.
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, _forward)
    out, err = proc.communicate(payload)
    stderr = err.decode("utf-8", errors="replace")
    if proc.returncode == 2 and UNKNOWN_VERB_LINE.search(stderr):
        sys.stderr.write(
            f"conexus: the installed CLI does not know the {verb} hook yet, so it "
            "is skipped this session. The plugin is newer than the CLI; restart "
            "Claude Code after the upgrade the version-lockstep hook starts.\n"
        )
        return 0
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
    sys.stderr.write(stderr)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
