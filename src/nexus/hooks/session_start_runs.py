# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Detect a ``session-start`` hook that did not finish (nexus-fban1).

Claude Code stops a hook at its limit, and a stopped or crashed hook's output never arrives, so the session starts without
its guidance, resume line or T1 handoff and nothing says so. Each plugin-hook run of the ``session-start`` verb writes a
marker, ``<config>/hook-runs/session-start.<claude pid>.<start, ms>.json``, before anything slow, naming its own process
(pid and start time), and removes it last. A marker is a lost start when its process is gone, or it is tagged crashed. A
marker whose process is running is never one, whatever its age: a wall clock that jumps or a laptop that sleeps makes a
running start look old.

Seen with Claude Code 2.1.358 on macOS: at the limit the hook's whole process group gets SIGTERM, which ends a Python
process without running ``finally``, so the marker stays.

Who says it:

* the plugin's prompt notice (``hooks/scripts/_lost_start.py``, a stdlib mirror of the reading half of this module) tells
  the user at the next prompt of the same Claude process;
* a later ``session-start`` adds one line to the model's context, but only for a marker no prompt will tell (one without
  ``notice_due``) or whose Claude process is gone, so that one session never takes the report of another that is still
  waiting to be prompted. ``notice_due`` is set when the plugin ships the notice, the run was attended and ``CLAUDE_PID``
  named its Claude process. A later start of the same Claude process notes its own source on such a marker
  (``now_source``), so that the prompt's advice fits the conversation the user is in;
* ``nx doctor`` counts them.

Whoever says it first moves the marker to ``hook-runs/unfinished/`` (the newest :data:`HISTORY_LIMIT` are kept). The verb
claims at the END of a run, not where it finds one: a run that is stopped too, or that finishes after the limit, shows
nothing it printed, so it leaves the older markers for the next one. A run that finished but could not remove its marker
leaves a ``.done`` file beside it.

Only a run Claude Code started as a plugin hook takes part: the limit is read from that plugin's own
``hooks/hooks.json`` (``CLAUDE_PLUGIN_ROOT``). A hand run has no limit and consumes no report. An unattended session
(``CLAUDE_CODE_SESSION_ATTENDED=0``, a ``claude -p`` child) reports nothing, and nothing is ever said to any session about
a lost start of one: the next run of the verb moves it to the history, for ``nx doctor``. A stop before the verb runs
(``uv`` or the interpreter still starting) leaves nothing to find.

Plain files, never a database. Standard library only at module scope: it runs on every session start.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from nexus._hook_runtime._io import _emit  # noqa: PLC2701 -- the shared never-stdout logging spine

RUNS_DIR_NAME = "hook-runs"
HISTORY_DIR_NAME = "unfinished"
#: Written in the config directory by every start that takes part, for ``nx doctor``.
LAST_START_NAME = "session-start-last-run.json"
#: The plugin file whose presence says the next prompt of this Claude process will tell the user.
PROMPT_NOTICE_PATH = "hooks/scripts/_lost_start.py"
#: Lost starts kept in the history, and unreported ones kept waiting.
HISTORY_LIMIT = 20

_PREFIX = "session-start."
_SUFFIX = ".json"
#: Beside a marker: its run finished, and only the removal of the marker failed.
_DONE_SUFFIX = ".done"
_PROC_PIDTBSDINFO = 3
#: An unreadable marker or a leftover temp file older than this is removed.
_LITTER_AGE_S = 86400.0
_MAX_MARKER_BYTES = 4096
_MAX_PID = 2**31 - 1
#: Sleeps between attempts to move or remove a marker a Windows scanner briefly holds.
_RETRY_DELAYS_S = (0.05, 0.1, 0.25)
#: On Windows the stop can miss the hook process, which then finishes a run whose output Claude Code has already dropped,
#: and writing that output still succeeds: only Claude Code's own clock separates the two. It starts with the process it
#: spawns (``uv``), so :func:`_spawned_at` reads it from there, and what is left after the last check (the write and the
#: interpreter's exit, both on that clock) is this much, at most a tenth of the limit.
_WRITE_MARGIN_S = 0.5
#: When that process cannot be found the verb has only its own, later, clock, and allows this much for the difference.
_LATE_MARGIN_S = 2.0
_SOURCES = frozenset({"startup", "resume", "clear", "compact", "fork"})

#: The line about a lost start. ``_lost_start.py`` carries the same texts (a test compares the rendered lines).
LOST_LINE = "An earlier session start ({source}, session {session}, {when}) {outcome}; {effect}."
DID_NOT_FINISH = "did not finish (Claude Code stops it at {limit} s)"
CRASHED = "crashed"
MORE_LOST = " ({more} more before it; nx doctor counts them)"
#: What a lost start cost, by its source. ``startup`` and ``compact`` have no T1 handoff and no resume line.
EFFECT_CLEAR = "its session guidance and resume line were lost and its T1 handoff may not have run"
EFFECT_HANDOFF = "its session guidance was lost and its T1 handoff may not have run"
EFFECT_GUIDANCE = "its session guidance was lost"


@dataclass(frozen=True)
class Run:
    """One marker: a session-start run that had not finished when it was read, or a lost one in the history."""

    path: Path
    session_id: str
    source: str
    claude_pid: int
    hook_pid: int
    hook_start: str | None
    started_at: float
    timeout_s: float
    crashed: bool
    #: The start token of the Claude process, recorded when its next prompt is to tell its user.
    claude_start: str | None = None
    attended: bool = True
    notice_due: bool = False


def hook_timeout_s(plugin_root: str | None) -> float | None:
    """The limit the plugin at *plugin_root* gives its ``nx-hook session-start`` entry, in seconds; None when there is no
    plugin root, its ``hooks.json`` cannot be read, or the entry states no positive number."""
    if not plugin_root:
        return None
    try:
        declared = json.loads((Path(plugin_root) / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        for group in declared["hooks"]["SessionStart"]:
            for hook in group["hooks"]:
                args = hook.get("args") or []
                if "nx-hook" in args and "session-start" in args:
                    limit = hook.get("timeout")
                    if isinstance(limit, bool) or not isinstance(limit, (int, float)):
                        return None
                    seconds = float(limit)
                    return seconds if math.isfinite(seconds) and seconds > 0 else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return None
    return None


def _libproc_start(pid: int) -> str | None:
    """The start time macOS's libproc holds for *pid*, spelled as ``os_start_time`` spells it; None when it cannot say
    (no such process, another user's). It starts no child process, as ``ps`` does."""
    import ctypes  # noqa: PLC0415 -- macOS hook runs only

    from nexus.identity.holder import format_instant  # noqa: PLC0415 -- as above

    class BsdInfo(ctypes.Structure):  # struct proc_bsdinfo, <sys/proc_info.h>
        _fields_ = [("head", ctypes.c_uint32 * 12), ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
                    ("tail", ctypes.c_uint32 * 6), ("start_tvsec", ctypes.c_uint64), ("start_tvusec", ctypes.c_uint64)]

    try:
        proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
        proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        info = BsdInfo()
        size = ctypes.sizeof(info)
        if proc_pidinfo(pid, _PROC_PIDTBSDINFO, 0, ctypes.byref(info), size) != size:
            return None
        return format_instant(datetime.fromtimestamp(info.start_tvsec, tz=timezone.utc))
    except (OSError, AttributeError, ValueError, OverflowError):
        return None


def process_start_token(pid: int) -> str | None:
    """When the process *pid* started, as an opaque string equal for one process and different for the next holder of the
    pid; None when it cannot be read. Linux counts ticks since boot, which a clock change does not move; elsewhere it is
    the OS start time (:func:`nexus.identity.holder.os_start_time`), which macOS is asked for through libproc first."""
    if sys.platform == "darwin" and (token := _libproc_start(pid)) is not None:
        return token
    if sys.platform == "win32" or not sys.platform.startswith("linux"):
        from nexus.identity.holder import os_start_time  # noqa: PLC0415 -- only a hook run or doctor reads it

        return os_start_time(pid)  # the creation FILETIME on Windows, ``ps`` on macOS
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            stat = handle.read(_MAX_MARKER_BYTES)
        return "ticks:" + stat.rsplit(b")", 1)[1].split()[19].decode("ascii")
    except (OSError, IndexError, UnicodeDecodeError):
        return None


def _process_is(pid: int, start: str | None) -> bool:
    """Whether *pid* still runs as the process that started at *start*. A start time that cannot be read, or was not
    recorded, reads as running."""
    from nexus.daemon.service_registry import pid_alive  # noqa: PLC0415 -- the one liveness probe; a heavy module

    if pid <= 0 or not pid_alive(pid):
        return False
    if start is None:
        return True
    token = process_start_token(pid)
    return token is None or token == start


def _done_flag(marker: Path) -> Path:
    return marker.with_name(marker.name + _DONE_SUFFIX)


def runs_dir(config_dir: Path) -> Path:
    return Path(config_dir) / RUNS_DIR_NAME


def _read_json(path: Path) -> object:
    with open(path, "rb") as handle:
        return json.loads(handle.read(_MAX_MARKER_BYTES))


def _read_run(path: Path) -> Run | None:
    try:
        body = _read_json(path)
        hook_start, claude_start = body["hook_start"], body.get("claude_start")
        run = Run(path, str(body["session_id"] or ""), str(body["source"] or ""), int(body["claude_pid"]),
                  int(body["hook_pid"]), hook_start if isinstance(hook_start, str) else None,
                  float(body["started_at"]), float(body["timeout_s"]), body.get("crashed") is True,
                  claude_start if isinstance(claude_start, str) else None,
                  body.get("attended") is not False, body.get("notice_due") is True)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None
    # A time no clock can format would break the report that names it, and a number no pid can be would break the probe.
    if not (0 < run.started_at < 1e11 and math.isfinite(run.timeout_s) and run.timeout_s > 0
            and 0 < run.hook_pid <= _MAX_PID and 0 <= run.claude_pid <= _MAX_PID):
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


def unfinished_runs(config_dir: Path, *, now: float, prune: bool = False, skip: Path | None = None) -> list[Run]:
    """The unreported lost starts, oldest first; *skip* is the caller's own marker. With *prune*, also remove unreadable
    markers and leftover temp files older than a day, and try again on the markers of finished runs."""
    found: list[Run] = []
    entries = _files(runs_dir(config_dir))
    names = {e.name for e in entries}
    for entry in entries:
        if skip is not None and entry.name == skip.name:
            continue
        if _is_marker(entry.name) and entry.name + _DONE_SUFFIX in names:  # it finished: never a lost start
            if prune:
                try:
                    os.unlink(entry.path)  # first: the flag stays for as long as the marker does
                    os.unlink(entry.path + _DONE_SUFFIX)
                except OSError:
                    pass
            continue
        run = _read_run(Path(entry.path)) if _is_marker(entry.name) else None
        if run is not None:
            if run.crashed or not _process_is(run.hook_pid, run.hook_start):
                found.append(run)
        elif prune and not (entry.name.endswith(_DONE_SUFFIX) and entry.name.removesuffix(_DONE_SUFFIX) in names):
            try:
                if now - entry.stat().st_mtime > _LITTER_AGE_S:
                    os.unlink(entry.path)
            except OSError:
                pass
    return sorted(found, key=lambda r: r.started_at)


def reported_runs(config_dir: Path) -> list[Run]:
    """The lost starts already reported (the bounded history), oldest first."""
    history = runs_dir(config_dir) / HISTORY_DIR_NAME
    found = [run for e in _files(history) if _is_marker(e.name) and (run := _read_run(Path(e.path))) is not None]
    return sorted(found, key=lambda r: r.started_at)


def _publish(path: Path, body: Mapping[str, object]) -> None:
    """Write *body* to *path* atomically, readable by its owner only. Raises OSError when it cannot."""
    from nexus._winsec import make_user_dir, open_private  # noqa: PLC0415 -- only a hook run writes
    from nexus.daemon.replace_guard import replace_with_retry  # noqa: PLC0415 -- as above

    make_user_dir(path.parent)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        fd = open_private(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)
        try:
            os.write(fd, json.dumps(body).encode("utf-8"))
        finally:
            os.close(fd)
        replace_with_retry(tmp, path, delays=_RETRY_DELAYS_S, raise_original=True)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_marker(config_dir: Path, *, session_id: str, source: str, claude_pid: int, timeout_s: float, now: float,
                 hook_pid: int | None = None, hook_start: str | None = None, attended: bool = True,
                 notice_due: bool = False) -> Path:
    """Publish one run's marker. Without *hook_pid* it names this process. *notice_due*: the next prompt of the Claude
    process will tell its user. Raises OSError when it cannot."""
    if hook_pid is None:
        hook_pid = os.getpid()
        hook_start = process_start_token(hook_pid)
    name_ms = int(now * 1000)
    while (path := runs_dir(config_dir) / f"{_PREFIX}{claude_pid}.{name_ms}{_SUFFIX}").exists():
        name_ms += 1  # a coarse clock, or two quick runs: never write over another run's marker
    _publish(path, {"session_id": session_id, "source": source, "claude_pid": claude_pid, "hook_pid": hook_pid,
                    "hook_start": hook_start, "started_at": now, "timeout_s": timeout_s, "crashed": False,
                    "attended": attended, "notice_due": notice_due,
                    # Only the reader that leaves a marker for that prompt needs it.
                    "claude_start": process_start_token(claude_pid) if notice_due else None})
    return path


def last_start(config_dir: Path) -> tuple[float, str | None] | None:
    """When the last session start that took part ran, and why it could not write its marker (None: it did); None when no
    start has been recorded."""
    try:
        body = _read_json(Path(config_dir) / LAST_START_NAME)
        at, error = float(body["at"]), body.get("error")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
        return None
    if not 0 < at < 1e11:
        return None
    return at, str(error)[:200] if error else None


def _remove(path: Path) -> None:
    for delay in (*_RETRY_DELAYS_S, None):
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
    """Move *runs* into the history and return those this call moved: of two that saw one lost start, one reports it."""
    if not runs:
        return []
    from nexus._winsec import make_user_dir  # noqa: PLC0415 -- only a start that found one pays for these
    from nexus.daemon.replace_guard import replace_with_retry  # noqa: PLC0415

    history = runs_dir(config_dir) / HISTORY_DIR_NAME
    make_user_dir(history)
    claimed: list[Run] = []
    for run in runs:
        try:
            replace_with_retry(run.path, history / run.path.name, delays=_RETRY_DELAYS_S, raise_original=True)
        except OSError:
            continue  # another moved it, or it cannot be moved: it is still there for the next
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
    outcome = CRASHED if latest.crashed else DID_NOT_FINISH.format(limit=f"{latest.timeout_s:g}")
    effect = {"clear": EFFECT_CLEAR, "resume": EFFECT_HANDOFF, "fork": EFFECT_HANDOFF}.get(source, EFFECT_GUIDANCE)
    line = LOST_LINE.format(source=source, session=session, when=when, outcome=outcome, effect=effect)
    return line + MORE_LOST.format(more=len(runs) - 1) if len(runs) > 1 else line


def _named_claude_pid(env: Mapping[str, str]) -> int:
    """The pid Claude Code names itself by to its hooks (``CLAUDE_PID``), or 0. The prompt notice knows no other."""
    try:
        pid = int(env.get("CLAUDE_PID", ""))
    except ValueError:
        return 0
    return pid if 0 < pid <= _MAX_PID else 0


def _claude_pid(env: Mapping[str, str]) -> int:
    """:func:`_named_claude_pid`; the process-tree walk is the fallback."""
    if pid := _named_claude_pid(env):
        return pid
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415 -- only without CLAUDE_PID

    return find_immediate_claude_pid()


def _warn(event: str, exc: BaseException) -> None:
    _emit("warning", event, error=f"{type(exc).__name__}: {str(exc)[:160]}")


def _spawned_at(claude_pid: int) -> float | None:
    """When the process Claude Code spawned for this hook was created (Unix time): the one of this process and its
    ancestors whose parent is *claude_pid*. Windows only; None when the chain cannot be read or never reaches it."""
    try:
        from nexus._install import winproc_core  # noqa: PLC0415 -- Windows only
        from nexus.session import _ppid_of  # noqa: PLC0415, PLC2701 -- the one parent-pid reader

        pid = os.getpid()
        for _ in range(12):  # python, launcher, nx-hook, python, uv: a few hops, and never a loop
            parent = _ppid_of(pid)
            if parent == claude_pid:
                return winproc_core.process_creation_unix(pid, winproc_core.ctypes_win_info_api())
            if not parent:
                return None
            pid = parent
    except Exception as exc:  # noqa: BLE001 -- the verb's own clock serves
        _warn("session_start_spawn_time_unread", exc)
    return None


class StartWatch:
    """One run of the verb: its own marker, and the lost starts it found. No method raises. Without a config directory and
    a limit it does nothing."""

    def __init__(self, *, config_dir: Path | None = None, timeout_s: float | None = None, claude_pid: int = 0,
                 attended: bool = True, notice_due: bool = False, head_start: float | None = None,
                 mono: Callable[[], float] = time.monotonic, platform: str = sys.platform) -> None:
        self._config_dir = config_dir
        self._timeout_s = timeout_s
        self._claude_pid = claude_pid
        self._attended = attended
        self._notice_due = notice_due
        #: How long Claude Code had been counting when this watch began; None when that is not known.
        self._head_start = head_start
        self._mono = mono
        self._platform = platform
        self._began = mono()
        self._source = ""
        self._marker: Path | None = None
        self._found: list[Run] = []

    @classmethod
    def begin(cls, *, session_id: str | None, source: str | None, env: Mapping[str, str] | None = None,
              clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
              platform: str = sys.platform) -> StartWatch:
        """Write this run's marker, then look for lost starts. Call before the slow parts."""
        env = os.environ if env is None else env
        watch = cls(mono=mono, platform=platform)
        try:
            plugin_root = env.get("CLAUDE_PLUGIN_ROOT")
            timeout_s = hook_timeout_s(plugin_root)
            if timeout_s is None:
                return watch
            from nexus.config import nexus_config_dir  # noqa: PLC0415 -- heavy; the run imports it anyway

            config_dir = nexus_config_dir()
            attended = env.get("CLAUDE_CODE_SESSION_ATTENDED") != "0"
            notice_due = bool(attended and _named_claude_pid(env) and (Path(plugin_root) / PROMPT_NOTICE_PATH).is_file())
            claude_pid = _claude_pid(env)
            head_start = None
            if platform == "win32" and (spawned := _spawned_at(claude_pid)) is not None:
                head_start = max(0.0, clock() - spawned)
            watch = cls(config_dir=config_dir, timeout_s=timeout_s, claude_pid=claude_pid, attended=attended,
                        notice_due=notice_due, head_start=head_start, mono=mono, platform=platform)
            error = watch.mark(session_id=session_id or "", source=source or "", now=clock())
            try:
                _publish(config_dir / LAST_START_NAME, {"at": clock(), "error": error})
            except Exception as exc:  # noqa: BLE001 -- the detector never costs the session start anything
                _warn("session_start_stamp_failed", exc)
            watch._scan(now=clock())
        except Exception as exc:  # noqa: BLE001 -- as above
            _warn("session_start_detector_failed", exc)
        return watch

    def mark(self, *, session_id: str, source: str, now: float) -> str | None:
        """Write this run's marker; returns why it could not, or None."""
        self._source = source
        if self._config_dir is None or self._timeout_s is None:
            return None
        try:
            self._marker = write_marker(self._config_dir, session_id=session_id, source=source,
                                        claude_pid=self._claude_pid, timeout_s=self._timeout_s, now=now,
                                        attended=self._attended, notice_due=self._notice_due)
        except Exception as exc:  # noqa: BLE001 -- as above
            _warn("session_start_marker_failed", exc)
            return f"{type(exc).__name__}: {str(exc)[:160]}"
        return None

    def _scan(self, *, now: float) -> None:
        found = unfinished_runs(self._config_dir, now=now, prune=True, skip=self._marker)
        if silent := [r for r in found if not r.attended]:  # no session is ever told of these; doctor counts them
            claim(self._config_dir, silent)
            found = [r for r in found if r.attended]
        if len(found) > HISTORY_LIMIT:  # where nobody is ever told, they must not pile up
            claim(self._config_dir, found[:-HISTORY_LIMIT])
            found = found[-HISTORY_LIMIT:]
        for run in found:
            if run.notice_due and run.claude_pid == self._claude_pid:
                self._note_source(run.path)
        self._found = found if self._attended else []

    def _note_source(self, marker: Path) -> None:
        """The prompt that will tell of *marker* is in the conversation this run starts, not the lost one's: the notice
        takes its advice from this source."""
        try:
            _publish(marker, {**_read_json(marker), "now_source": self._source})
        except Exception as exc:  # noqa: BLE001 -- the notice then goes by the lost start's own source
            _warn("session_start_marker_unnoted", exc)

    def _late(self) -> bool:
        """Whether Claude Code has given up, or may before this run's output reaches it."""
        if self._timeout_s is None:
            return False
        ran, margin = self._mono() - self._began, 0.0
        if self._platform == "win32":  # elsewhere the stop reaches the process: a run past its limit never gets here
            if self._head_start is None:
                margin = min(_LATE_MARGIN_S, self._timeout_s * 0.1)
            else:
                ran, margin = ran + self._head_start, min(_WRITE_MARGIN_S, self._timeout_s * 0.1)
        return ran >= self._timeout_s - margin

    def with_report(self, output: str | None) -> str | None:
        """*output* with the line about the lost starts this run claims, or *output* unchanged."""
        if self._config_dir is None or self._late():
            return output
        # A start whose Claude process still runs is told to its user at that process's next prompt, this one's or
        # another's; only once that process is gone does it fall to whoever starts next.
        found = [r for r in self._found if not (r.notice_due and _process_is(r.claude_pid, r.claude_start))]
        if not found:
            return output
        try:
            claimed = claim(self._config_dir, found)
            line = report_line(claimed)
        except Exception as exc:  # noqa: BLE001 -- as above
            _warn("session_start_lost_report_failed", exc)
            return output
        if line is None:
            return output
        _emit("warning", "session_start_lost_reported", count=len(claimed))
        return f"{output}\n\n{line}" if output else line

    def crashed(self) -> None:
        """Keep this run's marker, tagged: a start that raised printed nothing."""
        if self._marker is None:
            return
        try:
            _publish(self._marker, {**_read_json(self._marker), "crashed": True})
        except Exception as exc:  # noqa: BLE001 -- the marker stays untagged, and is reported once this process ends
            _warn("session_start_marker_untagged", exc)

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
            try:  # the run finished, so no reader may call it lost
                _publish(_done_flag(self._marker), {})
            except Exception as flag_exc:  # noqa: BLE001 -- as above
                _warn("session_start_marker_unflagged", flag_exc)
