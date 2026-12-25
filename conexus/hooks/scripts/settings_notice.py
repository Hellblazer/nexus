#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# /// script
# requires-python = ">=3.12"
# ///
"""Tell the user, at the first prompt of a session, when a conexus settings file has a problem (RDR-259 Decision 4 item 1, nexus-sby49.12).

It also tells them, at whichever prompt comes next, that a session start of this Claude process did not finish (nexus-fban1,
``_lost_start.py``): a ``/clear`` or a compaction can be lost in mid-session, so that check runs on every prompt. It lists one
directory and says nothing when no marker of this process is there.

Two files feed the hooks: a project's tracked ``.nexus/project.json`` and the user's ``conexus.json``. A broken one is not
an error the hooks can show on every call, and a misspelled key (``subagent-git``) changes nothing visible, so this hook is the
one place a session says so. It says nothing when there is no problem.

It is a UserPromptSubmit hook and speaks on the first prompt of a session only. Measured (nexus-sby49.12, 2026-11-26):

* Claude Desktop runs a plugin's SessionStart hooks but does not show their ``systemMessage`` (RDR-259 record 60). It shows a
  UserPromptSubmit ``systemMessage``, as a "Claude Code notice" above the reply (record 61). That is why this is not a
  SessionStart hook.
* The CLI shows both, so a hook on both would tell a CLI user twice. A headless ``claude -p`` run fires UserPromptSubmit too
  (it always has a prompt) and reports the message as a notice. A session that never takes a prompt has nobody to tell.
* UserPromptSubmit fires on every prompt, and the CLI shows the message each time. The first-prompt gate is
  ``_audience.claim_session_once``: one ``O_EXCL`` file per session id, so a later prompt costs one failed ``open`` and exits
  before the settings are read. The session id is the same across a resume (the notice does not repeat there) and new after
  ``/clear`` (it speaks again). The mark is a file in the system temporary directory (never the nexus configuration directory); when it cannot be
  made the hook stays silent, because a hook that cannot remember having spoken would speak on every prompt.

It prints one JSON object with two parts:

* a top-level ``systemMessage``, the user's message. Each line names a file, the problem and the value used; a misspelled key
  carries the reader's "did you mean". Any text a file controls (a key name, a rejected value) is already cleaned, quoted and
  cut to 60 bytes by the reader; the line is cleaned and cut again here. The message ends with the command that prints the
  same list.
* ``additionalContext``, one line for the model: the count, the file names and the pointer. It never carries file text.

The pointer is ``nx settings show`` when the ``nx`` found has a ``settings`` command (it is asked, once, and only when there is
a problem: an older CLI beside a newer plugin is normal, RDR-259 record 36), else the plugin's own copy of the reader run by its
absolute path, which works on a machine with no CLI.

Each problem is also logged once per session (``hook.log``, through ``note_problems``).

Standard library only, no ``nexus`` import: it runs under ``uv tool run python`` on a machine that may have no CLI. A repository
with no settings file starts no process. The settings helper is imported inside a ``try``; without it the hook is silent. It
exits 0 whatever happens: exit 2 from a UserPromptSubmit hook would block the user's prompt.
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


sys.dont_write_bytecode = True  # before the sibling imports: no .pyc in the plugin directory

import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The helper reads the two files and the committed copy; a helper that cannot be imported leaves the hook silent.
try:
    from _audience import (
        claim_session_once as _claim,
        clean_text as _clean,
        format_problem as _format,
        note_problems as _note,
        settings_problems as _problems,
    )
except BaseException:  # noqa: BLE001 -- the fallbacks are the contract: no problems, nothing to say
    def _claim(kind: str, payload: object) -> None:
        return None

    def _clean(text: object, limit: int = 60) -> str:
        return ""

    def _format(problem: object) -> str:
        return ""

    def _note(payload: object, problems: object) -> None:
        return None

    def _problems(payload: object, head: bool = True) -> list:
        return []


#: The name of the once-per-session mark.
MARK_KIND = "settings-notice"

#: Problems printed one to a line; the rest are counted.
MAX_SHOWN = 5

#: The most bytes one problem line, and one file name in the model's line, may take.
LINE_BYTES = 200
NAME_BYTES = 60

#: The most files the model's line names, and the most seconds the question to ``nx`` may take (the prompt waits for it).
MAX_FILES = 4
PROBE_TIMEOUT_S = 5


def _read_payload() -> dict:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


def _nx() -> "str | None":
    """The ``nx`` program, found the way the plugin's launcher finds it (the generation layout, then PATH off the current
    directory), or None. A project directory may hold a program of that name, so the bare PATH lookup is not used."""
    try:
        import _cli_lookup  # noqa: PLC0415 -- only a session with a problem pays for it

        return _cli_lookup.resolve("nx")
    except BaseException:  # noqa: BLE001
        return None


def _nx_has_settings() -> bool:
    """Whether the installed ``nx`` has the ``settings`` command: ``nx settings --help`` exits 0 (an older CLI exits 2)."""
    exe = _nx()
    if exe is None:
        return False
    try:
        proc = subprocess.run(  # noqa: S603 -- the resolved CLI, a fixed argv, no shell
            [exe, "settings", "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_TIMEOUT_S, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _stdlib_command() -> str:
    """The plugin's own reader, run by its absolute path (works with no CLI)."""
    reader = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_audience.py")
    if " " in reader:
        reader = '"' + reader + '"'
    return ("python" if os.name == "nt" else "python3") + " " + reader + " show"


def _plural(n: int) -> str:
    return f"{n} problem" + ("" if n == 1 else "s")


def _message(problems: list, has_nx: bool) -> str:
    lines = [f"conexus settings: {_plural(len(problems))}"]
    for p in problems[:MAX_SHOWN]:
        lines.append("  " + _clean(_format(p), LINE_BYTES))
    if len(problems) > MAX_SHOWN:
        lines.append(f"  and {len(problems) - MAX_SHOWN} more")
    if has_nx:
        lines.append("Run `nx settings show` for every setting and where it came from, or `nx settings check` to list only the problems.")
    else:
        lines.append("Run `" + _stdlib_command() + "` for every setting and where it came from.")
    return "\n".join(lines)


def _context(problems: list, has_nx: bool) -> str:
    files: list[str] = []
    for p in problems:
        name = _clean(getattr(p, "file", ""), NAME_BYTES)
        if name and name not in files:
            files.append(name)
    named = ", ".join(files[:MAX_FILES]) + (" and more" if len(files) > MAX_FILES else "")
    run = "`nx settings show` (`nx settings check` lists only the problems)" if has_nx else "`" + _stdlib_command() + "`"
    return (
        f"conexus settings: {_plural(len(problems))} in {named}. The user was shown them with their first prompt; "
        f"if they did not see them, tell them to run {run}."
    )


def _output(problems: list, has_nx: bool) -> dict:
    return {
        "systemMessage": _message(problems, has_nx),
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": _context(problems, has_nx)},
    }


def _lost_start_notice() -> "tuple[str, str] | None":
    """``_lost_start.notice`` (nexus-fban1), or None when the module cannot be used."""
    try:
        import _lost_start  # noqa: PLC0415 -- beside this file

        return _lost_start.notice()
    except BaseException:  # noqa: BLE001
        return None


def _settings_output(payload: dict) -> "dict | None":
    """The settings part, on the first prompt of a session only: a later one stops at the mark, before any settings read."""
    if _claim(MARK_KIND, payload) is not True:
        return None
    problems = _problems(payload)
    if not problems:
        return None
    _note(payload, problems)
    return _output(problems, _nx_has_settings())


def _with_lost_start(out: "dict | None", lost: "tuple[str, str]") -> dict:
    """*out* with the lost start's message and model line first."""
    user, model = lost
    if out is None:
        return {"systemMessage": user, "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": model}}
    out["systemMessage"] = user + "\n" + out["systemMessage"]
    out["hookSpecificOutput"]["additionalContext"] = model + "\n" + out["hookSpecificOutput"]["additionalContext"]
    return out


def main() -> int:
    try:
        payload = _read_payload()
        if sys.stdout is None:
            return 0
        lost = _lost_start_notice()  # it claims what it returns, so nothing below may keep it from being printed
        try:
            out = _settings_output(payload)
        except BaseException:  # noqa: BLE001
            out = None
        if lost is not None:
            out = _with_lost_start(out, lost)
        if out is None:
            return 0
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    except OSError:
        # The reader went away. Point fd 1 at the null device so the interpreter's own flush at exit does not report the dead pipe.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        except OSError:
            pass
    except BaseException:  # noqa: BLE001 -- see the docstring: exit 0 whatever happens
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
