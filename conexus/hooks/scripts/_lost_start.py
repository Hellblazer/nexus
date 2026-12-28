# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tell this Claude process's user that a session start of theirs did not finish (nexus-fban1).

The CLI's ``session-start`` verb writes a marker before anything slow and removes it last
(``nexus.hooks.session_start_runs``, which this mirrors for reading; it cannot be imported: a plugin hook runs on a machine
with no ``nexus``, and on every prompt the import would cost more than the check). A marker of this Claude process
(``CLAUDE_PID``) whose hook process is gone, or that is tagged crashed, is moved to ``hook-runs/unfinished/`` and returned
as one notice, so it is said once. ``settings_notice.py`` prints it. An unattended run's marker is left alone (nobody is
told of those), as are a finished run's (a ``.done`` file beside it) and one an earlier holder of this pid left.

With no such marker the cost is one directory listing. Standard library only; :func:`notice` never raises.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time

PREFIX = "session-start."
SUFFIX = ".json"
DONE_SUFFIX = ".done"
HISTORY_LIMIT = 20
MAX_MARKER_BYTES = 4096
MAX_PID = 2**31 - 1
SOURCES = ("startup", "resume", "clear", "compact", "fork")

#: The same texts as the CLI's (a test compares the rendered lines).
LOST_LINE = "An earlier session start ({source}, session {session}, {when}) {outcome}; {effect}."
DID_NOT_FINISH = "did not finish (Claude Code stops it at {limit} s)"
CRASHED = "crashed"
MORE_LOST = " ({more} more before it; nx doctor counts them)"
EFFECT_CLEAR = "its session guidance and resume line were lost and its T1 handoff may not have run"
EFFECT_HANDOFF = "its session guidance was lost and its T1 handoff may not have run"
EFFECT_GUIDANCE = "its session guidance was lost"

#: What the user reads; the model is told the line alone, since nothing here says whether the message was shown.
USER_NOTICE = "conexus: {line} {advice}"
#: ``/clear`` is advised only where the session the user is now in has no conversation to drop: the source of the latest
#: lost start, or of a later start of this Claude process (``now_source``).
ADVICE_CLEAR = "Run /clear to start again, or `nx brief me` for your startup note."
ADVICE_KEEP = "Run `nx brief me` for your startup note; /clear would drop this conversation."


def _config_dir() -> str:
    """``nexus.config.nexus_config_dir``, which wrote the markers."""
    override = os.environ.get("NEXUS_CONFIG_DIR", "").strip()
    return override or os.path.join(os.path.expanduser("~"), ".config", "nexus")


def start_token(pid: int) -> "str | None":
    """``nexus.hooks.session_start_runs.process_start_token`` on POSIX; None on Windows, where a running pid is then taken
    for the process that wrote the marker (the next session start reads its start time)."""
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                stat = handle.read(MAX_MARKER_BYTES)
            return "ticks:" + stat.rsplit(b")", 1)[1].split()[19].decode("ascii")
        except (OSError, IndexError, UnicodeDecodeError):
            return None
    if os.name == "nt":
        return None
    import subprocess  # noqa: PLC0415 -- only a marker whose pid is running reaches this
    from datetime import datetime  # noqa: PLC0415

    from _exec_path import which_off_cwd  # noqa: PLC0415

    ps = which_off_cwd("ps")
    if ps is None:
        return None
    try:
        out = subprocess.run(  # noqa: S603 -- ps found off the current directory, a fixed argv, no shell
            [ps, "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, encoding="ascii", errors="replace",
            timeout=2, check=True, stdin=subprocess.DEVNULL, env={**os.environ, "TZ": "UTC", "LC_ALL": "C"},
        ).stdout
        return datetime.strptime(out.strip(), "%a %b %d %H:%M:%S %Y").strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _lost(body: dict) -> bool:
    """Whether the run that wrote *body* will never finish: tagged crashed, or its process is gone."""
    if body.get("crashed") is True:
        return True
    from _endpoint_resolve import pid_alive  # noqa: PLC0415 -- only this process's own markers pay for it

    pid = body["hook_pid"]
    if not pid_alive(pid):
        return True
    recorded = body.get("hook_start")
    if not isinstance(recorded, str):
        return False
    token = start_token(pid)
    return token is not None and token != recorded


def _read(path: str) -> "dict | None":
    """The marker at *path* with its numbers checked, or None."""
    try:
        with open(path, "rb") as handle:
            body = json.loads(handle.read(MAX_MARKER_BYTES))
        body["hook_pid"] = int(body["hook_pid"])
        body["started_at"] = float(body["started_at"])
        body["timeout_s"] = float(body["timeout_s"])
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None
    if not (0 < body["hook_pid"] <= MAX_PID and 0 < body["started_at"] < 1e11
            and math.isfinite(body["timeout_s"]) and body["timeout_s"] > 0):
        return None
    return body


def _latest(runs: list) -> dict:
    return max(runs, key=lambda body: body["started_at"])


def _line(runs: list) -> str:
    """``session_start_runs.report_line``: one line naming the latest. A marker is a file, so only a known source and id
    characters are printed."""
    latest = _latest(runs)
    source = latest.get("source")
    source = source if source in SOURCES else "unknown source"
    session = "".join(c for c in str(latest.get("session_id") or "") if c.isascii() and (c.isalnum() or c in "-_"))[:8]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(latest["started_at"]))
    outcome = CRASHED if latest.get("crashed") is True else DID_NOT_FINISH.format(limit=f"{latest['timeout_s']:g}")
    effect = {"clear": EFFECT_CLEAR, "resume": EFFECT_HANDOFF, "fork": EFFECT_HANDOFF}.get(source, EFFECT_GUIDANCE)
    line = LOST_LINE.format(source=source, session=session or "unknown", when=when, outcome=outcome, effect=effect)
    return line + MORE_LOST.format(more=len(runs) - 1) if len(runs) > 1 else line


def _trim(history: str) -> None:
    """Keep the newest :data:`HISTORY_LIMIT` of the history, by the start time in each name."""
    def start_ms(name: str) -> int:
        try:
            return int(name[len(PREFIX):-len(SUFFIX)].rsplit(".", 1)[-1])
        except ValueError:
            return 0

    names = sorted((n for n in os.listdir(history) if n.startswith(PREFIX) and n.endswith(SUFFIX)),
                   key=start_ms, reverse=True)
    for name in names[HISTORY_LIMIT:]:
        try:
            os.unlink(os.path.join(history, name))
        except OSError:
            pass


def _claim_lost() -> list:
    """This process's lost starts, moved to the history; only those this call moved."""
    claude = int(os.environ.get("CLAUDE_PID", "0"))
    if claude <= 0:
        return []
    runs_dir = os.path.join(_config_dir(), "hook-runs")
    mine = f"{PREFIX}{claude}."
    names = [n for n in os.listdir(runs_dir) if n.startswith(mine) and n.endswith(SUFFIX)]
    claimed: list = []
    history = os.path.join(runs_dir, "unfinished")
    for name in names:
        path = os.path.join(runs_dir, name)
        if not os.path.isfile(path) or os.path.exists(path + DONE_SUFFIX):
            continue
        body = _read(path)
        if body is None or body.get("attended") is False or not _lost(body):
            continue
        recorded = body.get("claude_start")
        if isinstance(recorded, str) and start_token(claude) not in (None, recorded):
            continue  # another Claude process once had this pid: the next session start says it
        os.makedirs(history, mode=0o700, exist_ok=True)
        try:
            os.replace(path, os.path.join(history, name))
        except OSError:
            continue  # another call moved it, or a scanner holds it: the next prompt tries again
        claimed.append(body)
    if claimed:
        _trim(history)
    return claimed


def notice() -> "tuple[str, str] | None":
    """``(the user's message, the model's line)`` for this process's lost starts, claimed; None when there are none."""
    try:
        runs = _claim_lost()
        if not runs:
            return None
        line = _line(runs)
        latest = _latest(runs)
        advice = ADVICE_CLEAR if latest.get("now_source", latest.get("source")) in ("startup", "clear") else ADVICE_KEEP
        return USER_NOTICE.format(line=line, advice=advice), line
    except BaseException:  # noqa: BLE001 -- a UserPromptSubmit hook never fails the prompt
        return None
