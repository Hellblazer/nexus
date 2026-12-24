# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Detect a ``session-start`` hook Claude Code killed at its timeout (nexus-fban1).

A killed hook runs nothing after the signal and its output is discarded, so the session starts without its guidance,
resume line or T1 handoff and nothing says so. Each plugin-hook run of the ``session-start`` verb writes a marker,
``<config>/hook-runs/session-start.<claude pid>.<start, ms>.json``, before its slow parts and removes it last. A marker
older than the hook's timeout is a run that never finished. The next run that finishes moves such markers to
``hook-runs/killed/`` (the newest :data:`HISTORY_LIMIT` are kept, for ``nx doctor``) and adds one line about them to
its output.

Seen with Claude Code 2.1.358 on macOS: at the timeout the hook's whole process group gets SIGTERM, which ends a Python
process without running ``finally``, so the marker stays.

The report is claimed at the END of a run, not where it is found: a run that is killed too, or that finishes after the
limit, shows nothing it printed, so it leaves the older markers for the next one.

Only a run Claude Code started as a plugin hook takes part: the limit is read from that plugin's own
``hooks/hooks.json`` (``CLAUDE_PLUGIN_ROOT``). A hand run has no limit and consumes no report. An unattended session
(``CLAUDE_CODE_SESSION_ATTENDED=0``, a ``claude -p`` child) records its own run and leaves the reports for a session a
person reads. A kill before the verb runs (``uv`` or the interpreter still starting) leaves nothing to find.

Plain files, never a database. Standard library only at module scope: it runs on every session start.
"""
from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from nexus._hook_runtime._io import _emit  # noqa: PLC2701 -- the shared never-stdout logging spine

RUNS_DIR_NAME = "hook-runs"
HISTORY_DIR_NAME = "killed"
#: Reported kills kept for ``nx doctor``.
HISTORY_LIMIT = 20

_PREFIX = "session-start."
_SUFFIX = ".json"
#: An unreadable marker or a leftover temp file older than this is removed.
_LITTER_AGE_S = 86400.0
_MAX_MARKER_BYTES = 4096
#: Sleeps between attempts to remove a marker a Windows scanner briefly holds.
_UNLINK_RETRY_DELAYS_S = (0.05, 0.1, 0.25)
_SOURCES = frozenset({"startup", "resume", "clear", "compact", "fork"})

#: The line the next session reads.
KILLED_LINE = "The last session start ({source}, session {session}, {when}) was killed after the {limit} s limit; {effect}."
MORE_KILLED = " ({more} more killed before it; nx doctor counts them)"
#: What a killed run cost, by its source. ``startup`` and ``compact`` have no T1 handoff and no resume line.
EFFECT_CLEAR = "its resume line was lost and its T1 handoff may not have run"
EFFECT_HANDOFF = "its T1 handoff may not have run"
EFFECT_GUIDANCE = "its session guidance was lost"


@dataclass(frozen=True)
class Run:
    """One marker: a session-start run that had not finished when it was read, or a killed one in the history."""

    path: Path
    session_id: str
    source: str
    claude_pid: int
    started_at: float
    timeout_s: float


def hook_timeout_s(plugin_root: str | None) -> float | None:
    """The limit the plugin at *plugin_root* gives its ``nx-hook session-start`` entry, in seconds; None when there is no
    plugin root, its ``hooks.json`` cannot be read, or the entry states none."""
    if not plugin_root:
        return None
    try:
        declared = json.loads((Path(plugin_root) / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        for group in declared["hooks"]["SessionStart"]:
            for hook in group["hooks"]:
                args = hook.get("args") or []
                if "nx-hook" in args and "session-start" in args:
                    limit = hook.get("timeout")
                    return float(limit) if isinstance(limit, (int, float)) and limit > 0 else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def runs_dir(config_dir: Path) -> Path:
    return Path(config_dir) / RUNS_DIR_NAME


def _read_run(path: Path) -> Run | None:
    try:
        with open(path, "rb") as handle:
            body = json.loads(handle.read(_MAX_MARKER_BYTES))
        run = Run(path, str(body["session_id"] or ""), str(body["source"] or ""), int(body["claude_pid"]),
                  float(body["started_at"]), float(body["timeout_s"]))
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None
    # A time no clock can format would break the report that names it.
    if not (0 < run.started_at < 1e11 and math.isfinite(run.timeout_s) and run.timeout_s > 0):
        return None
    return run


def _files(directory: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(directory) as entries:
            return [e for e in entries if e.is_file()]
    except OSError:
        return []


def _is_marker(name: str) -> bool:
    return name.startswith(_PREFIX) and name.endswith(_SUFFIX)


def killed_runs(config_dir: Path, *, now: float, prune: bool = False) -> list[Run]:
    """The unreported markers older than their own limit, oldest first. With *prune*, also remove unreadable markers and
    leftover temp files older than a day."""
    found: list[Run] = []
    for entry in _files(runs_dir(config_dir)):
        run = _read_run(Path(entry.path)) if _is_marker(entry.name) else None
        if run is not None:
            if now - run.started_at > run.timeout_s:
                found.append(run)
        elif prune:
            try:
                if now - entry.stat().st_mtime > _LITTER_AGE_S:
                    os.unlink(entry.path)
            except OSError:
                pass
    return sorted(found, key=lambda r: r.started_at)


def reported_runs(config_dir: Path) -> list[Run]:
    """The kills already reported (the bounded history), oldest first."""
    history = runs_dir(config_dir) / HISTORY_DIR_NAME
    found = [run for e in _files(history) if _is_marker(e.name) and (run := _read_run(Path(e.path))) is not None]
    return sorted(found, key=lambda r: r.started_at)


def write_marker(config_dir: Path, *, session_id: str, source: str, claude_pid: int, timeout_s: float,
                 now: float) -> Path:
    """Publish one run's marker atomically, readable by its owner only. Raises OSError when it cannot."""
    from nexus._winsec import make_user_dir, open_private  # noqa: PLC0415 -- only a hook run writes
    from nexus.daemon.replace_guard import replace_with_retry  # noqa: PLC0415 -- as above

    directory = runs_dir(config_dir)
    make_user_dir(directory)
    path = directory / f"{_PREFIX}{claude_pid}.{int(now * 1000)}{_SUFFIX}"
    tmp = directory / f".{path.name}.{os.getpid()}.tmp"
    body = {"session_id": session_id, "source": source, "claude_pid": claude_pid, "started_at": now,
            "timeout_s": timeout_s}
    try:
        fd = open_private(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)
        try:
            os.write(fd, json.dumps(body).encode("utf-8"))
        finally:
            os.close(fd)
        replace_with_retry(tmp, path, raise_original=True)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def _remove(path: Path) -> None:
    for delay in (*_UNLINK_RETRY_DELAYS_S, None):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _name_start_ms(name: str) -> int:
    try:
        return int(name[len(_PREFIX):-len(_SUFFIX)].rsplit(".", 1)[-1])
    except ValueError:
        return 0


def claim(config_dir: Path, runs: list[Run]) -> list[Run]:
    """Move *runs* into the history and return those this call moved: of two starts that saw one kill, one reports it."""
    if not runs:
        return []
    from nexus._winsec import make_user_dir  # noqa: PLC0415 -- only a start that found a kill pays for these
    from nexus.daemon.replace_guard import replace_with_retry  # noqa: PLC0415

    history = runs_dir(config_dir) / HISTORY_DIR_NAME
    make_user_dir(history)
    claimed: list[Run] = []
    for run in runs:
        try:
            replace_with_retry(run.path, history / run.path.name, raise_original=True)
        except OSError:
            continue  # another start moved it, or it cannot be moved: it is still there for the next
        claimed.append(run)
    names = sorted((e.name for e in _files(history) if _is_marker(e.name)), key=_name_start_ms, reverse=True)
    for name in names[HISTORY_LIMIT:]:
        try:
            _remove(history / name)
        except OSError:
            pass
    return claimed


def one_line_fields(run: Run) -> tuple[str, str, str]:
    """``(source, short session id, local start time)`` of *run*, safe to print: a marker is a file, so only a known
    source and id characters reach the context."""
    source = run.source if run.source in _SOURCES else "unknown source"
    session = "".join(c for c in run.session_id if c.isascii() and (c.isalnum() or c in "-_"))[:8] or "unknown"
    return source, session, datetime.fromtimestamp(run.started_at).strftime("%Y-%m-%d %H:%M")


def report_line(runs: list[Run]) -> str | None:
    """The one line about *runs*, naming the latest; None when there are none."""
    if not runs:
        return None
    latest = max(runs, key=lambda r: r.started_at)
    source, session, when = one_line_fields(latest)
    effect = {"clear": EFFECT_CLEAR, "resume": EFFECT_HANDOFF, "fork": EFFECT_HANDOFF}.get(source, EFFECT_GUIDANCE)
    line = KILLED_LINE.format(source=source, session=session, when=when, limit=f"{latest.timeout_s:g}", effect=effect)
    return line + MORE_KILLED.format(more=len(runs) - 1) if len(runs) > 1 else line


def _claude_pid(env: Mapping[str, str]) -> int:
    """Claude Code names itself to its hooks in ``CLAUDE_PID``; the process-tree walk is the fallback."""
    try:
        pid = int(env.get("CLAUDE_PID", ""))
    except ValueError:
        pid = 0
    if pid > 0:
        return pid
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415 -- only without CLAUDE_PID

    return find_immediate_claude_pid()


def _warn(event: str, exc: BaseException) -> None:
    _emit("warning", event, error=f"{type(exc).__name__}: {str(exc)[:160]}")


class StartWatch:
    """One run of the verb: the kills it found when it began, and its own marker. No method raises."""

    def __init__(self, config_dir: Path | None, found: list[Run], marker: Path | None, timeout_s: float | None,
                 began: float, mono: Callable[[], float]) -> None:
        self._config_dir = config_dir
        self._found = found
        self._marker = marker
        self._timeout_s = timeout_s
        self._began = began
        self._mono = mono

    @classmethod
    def begin(cls, *, session_id: str | None, source: str | None, env: Mapping[str, str] | None = None,
              clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic) -> StartWatch:
        """Look for killed runs, then write this run's marker. Call before the slow parts."""
        env = os.environ if env is None else env
        began = mono()
        config_dir: Path | None = None
        found: list[Run] = []
        marker: Path | None = None
        timeout_s = hook_timeout_s(env.get("CLAUDE_PLUGIN_ROOT"))
        if timeout_s is None:
            return cls(None, found, None, None, began, mono)
        try:
            from nexus.config import nexus_config_dir  # noqa: PLC0415 -- heavy; the run imports it anyway

            config_dir = nexus_config_dir()
            if env.get("CLAUDE_CODE_SESSION_ATTENDED") != "0":
                found = killed_runs(config_dir, now=clock(), prune=True)
        except Exception as exc:  # noqa: BLE001 -- the detector never costs the session start anything
            _warn("session_start_kill_scan_failed", exc)
        if config_dir is not None:
            try:
                marker = write_marker(config_dir, session_id=session_id or "", source=source or "",
                                      claude_pid=_claude_pid(env), timeout_s=timeout_s, now=clock())
            except Exception as exc:  # noqa: BLE001 -- as above
                _warn("session_start_marker_failed", exc)
        return cls(config_dir, found, marker, timeout_s, began, mono)

    def _late(self) -> bool:
        return self._timeout_s is not None and self._mono() - self._began >= self._timeout_s

    def with_report(self, output: str | None) -> str | None:
        """*output* with the line about the kills this run claims, or *output* unchanged."""
        if self._config_dir is None or not self._found or self._late():
            return output
        try:
            claimed = claim(self._config_dir, self._found)
            line = report_line(claimed)
        except Exception as exc:  # noqa: BLE001 -- as above
            _warn("session_start_kill_report_failed", exc)
            return output
        if line is None:
            return output
        _emit("warning", "session_start_killed_reported", count=len(claimed))
        return f"{output}\n\n{line}" if output else line

    def finish(self) -> None:
        """Remove this run's marker. A run past its limit keeps it: Claude Code has already given up on its output."""
        if self._marker is None:
            return
        if self._late():
            _emit("warning", "session_start_overran", limit_s=self._timeout_s)
            return
        try:
            _remove(self._marker)
        except OSError as exc:
            _warn("session_start_marker_left", exc)
