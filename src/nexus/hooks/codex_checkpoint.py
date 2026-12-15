# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The working-state checkpoint a Codex session carries across a compaction (RDR-268 Step 7, nexus-c6t9v.2.11).

Codex gives PreCompact and PostCompact no way to add context (their output schema holds only the universal fields), but it
runs SessionStart again with ``source: "compact"`` on the first turn after a compaction (verified against 0.177.4 in
tests/test_codex_hook_parser_live.py). So PreCompact writes this file and that SessionStart reads it back, once.

The file lives in ``<config dir>/codex-compact-checkpoints/<thread id>.g<generation>.md`` (mode 0600, written atomically) and holds
what a summary tends to lose and a hook can read without the network: the branch, HEAD, changed files and recent commits of the
payload's ``cwd``, and the beads in progress. State is scoped to the thread (Codex's ``session_id``, so a fork, a new thread, never
reads its parent's file) and to the thread's binding generation (:mod:`nexus.hooks.codex_binding`): the generation is read from the
engine at the write and at the restore, a checkpoint is served only to the generation it was written for, and a write under a new
generation removes the older files of the thread. A thread with no binding is generation ``none``. When the engine cannot be asked
at the restore, the newest file of the thread is served with a note saying the generation was not checked. The threads-board entry
is not copied: SessionStart loads it from the engine itself.

Never raises, and the whole write is bounded: one shared deadline, :data:`WRITE_DEADLINE_S`, covers the engine read and every probe
(each probe gets the lesser of :data:`PROBE_TIMEOUT_S` and what is left), and a write that runs out of time writes what it gathered
and says where it stopped. PreCompact's timeout in ``hooks.json`` is 10 s, which is why the deadline is 6 s. A checkpoint is a
convenience; a failure here must not hold up a compaction.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nexus.hooks import codex_binding

#: Largest checkpoint file, and so the largest thing a restore can add to the model's context.
CHECKPOINT_MAX_BYTES: int = 8_000
#: Changed files, recent commits and beads listed: more is counted, not listed.
MAX_STATUS_LINES: int = 40
MAX_COMMIT_LINES: int = 5
MAX_BEAD_LINES: int = 20
#: A checkpoint older than this is not restored (a compaction that used it would have used it long before), and a write removes
#: the checkpoints of other threads older than :data:`PRUNE_AFTER`.
MAX_AGE: timedelta = timedelta(days=7)
PRUNE_AFTER: timedelta = timedelta(days=2)
#: Each subprocess is bounded, and so is the whole write (the engine read and every probe share the second).
PROBE_TIMEOUT_S: float = 4.0
WRITE_DEADLINE_S: float = 6.0
DEADLINE_NOTE: str = "(stopped at the write deadline; later sections were not gathered)"
CUT_MARKER: str = "\n[checkpoint cut at the size bound]\n"

#: Codex thread ids are UUIDs; anything else is not a file name this module will make.
_SESSION = re.compile(r"[0-9a-fA-F][0-9a-fA-F-]{7,63}")
_STAMP = re.compile(r"^written: (\S+)$", re.MULTILINE)
_GENERATION = re.compile(r"[0-9]+|none|unknown")

#: ``probe(argv, cwd, timeout)`` returns a command's stdout, or None when it cannot run, fails or is not installed.
Probe = Callable[[list[str], Path, float], "str | None"]


def _run(argv: list[str], cwd: Path, timeout: float) -> str | None:
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 -- deferred: a hook process pays for the import only when it spawns
    from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415 -- stdlib-only, deferred with the spawn

    try:
        # The head is resolved off the project directory (a hook runs with the project as its cwd): a tool found only there is
        # as good as missing. run_bounded kills the child's whole group at the timeout.
        done = run_bounded(argv_off_cwd(argv), cwd=cwd, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def checkpoint_dir() -> Path:
    from nexus.config import nexus_config_dir  # noqa: PLC0415 -- the hook pays for the config import only when it writes or reads

    return nexus_config_dir() / "codex-compact-checkpoints"


def session_key(session_id: object) -> str | None:
    """The file stem for a thread id, or None when the id could not be one."""
    return session_id if isinstance(session_id, str) and _SESSION.fullmatch(session_id) else None


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lines(text: str | None, limit: int) -> tuple[list[str], int]:
    rows = [line for line in (text or "").splitlines() if line.strip()]
    return rows[:limit], max(0, len(rows) - limit)


def _body(payload: dict, now: datetime, probe: Probe, deadline: float) -> str:
    cwd_raw = payload.get("cwd")
    cwd = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw else Path.cwd()
    trigger = payload.get("trigger") if payload.get("trigger") in ("manual", "auto") else "unknown"
    stopped = False

    def timed(*argv: str) -> str | None:
        """Run one probe under what is left of the deadline. The head is a tool name, resolved off the cwd where the probe spawns."""
        nonlocal stopped
        left = deadline - time.monotonic()
        if left <= 0:
            stopped = True
            return None
        return probe(list(argv), cwd, min(PROBE_TIMEOUT_S, left))

    out = ["# conexus checkpoint", f"session: {payload['session_id']}", f"trigger: {trigger}", f"written: {_stamp(now)}",
           f"cwd: {cwd}", "", "## git"]
    branch = timed("git", "rev-parse", "--abbrev-ref", "HEAD")
    if branch is None:
        out.append("git: not gathered" if stopped else "git: not available here")
    else:
        out.append(f"branch: {branch.strip()}")
        head = timed("git", "log", "-1", "--format=%h %s")
        out.append(f"head: {head.strip()}" if head else "head: unknown")
        status, more = _lines(timed("git", "status", "--short"), MAX_STATUS_LINES)
        out.append(f"changed files ({len(status) + more}):" if status else "changed files: none")
        out.extend(status)
        if more:
            out.append(f"... and {more} more changed files")
        commits, _ = _lines(timed("git", "log", f"-{MAX_COMMIT_LINES}", "--format=%h %s"), MAX_COMMIT_LINES)
        if commits:
            out.append("recent commits:")
            out.extend(commits)
    beads, more_beads = _lines(timed("bd", "list", "--status=in_progress"), MAX_BEAD_LINES)
    if beads:
        out += ["", "## beads in progress", *beads]
        if more_beads:
            out.append(f"... and {more_beads} more")
    if stopped or time.monotonic() >= deadline:
        out += ["", DEADLINE_NOTE]
    out += ["", "## to do after the compaction",
            "Your threads-board entry loads at the start of the thread when the engine answers; if it is missing, read it "
            "(memory_search project `threads`). Check your mailbox subscription (`tuple_subscriptions`); the checkpoint does not copy it."]
    return "\n".join(out) + "\n"


def _cut(text: str, limit: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    room = limit - len(CUT_MARKER.encode("utf-8"))
    return data[:room].decode("utf-8", errors="ignore") + CUT_MARKER


def _name(key: str, generation: str) -> str:
    return f"{key}.g{generation}"


def write(payload: dict, *, now: datetime | None = None, probe: Probe | None = None,
          binding: codex_binding.Binding | None = None) -> Path | None:
    """Write this thread's checkpoint for its binding generation; return its path, or None when nothing was written."""
    try:
        key = session_key(payload.get("session_id"))
        if key is None:
            return None
        deadline = time.monotonic() + WRITE_DEADLINE_S
        now = now or datetime.now(timezone.utc)
        if binding is None:
            binding = codex_binding.thread_state(key, with_board=False, seconds=min(codex_binding.STATE_DEADLINE_S, WRITE_DEADLINE_S / 2)).binding
        name = _name(key, binding.generation)
        text = _cut(_body(payload, now, probe or _run, deadline), CHECKPOINT_MAX_BYTES)
        from nexus._winsec import restrict_to_owner  # noqa: PLC0415 -- deferred: the hook pays for it only when it writes

        directory = checkpoint_dir()
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{key}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            restrict_to_owner(tmp)  # owner-only on Windows too (nexus._winsec), before the file takes its name
            os.replace(tmp, directory / f"{name}.md")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        _drop_other_generations(directory, key, name)
        _prune(directory, key, now)
        return directory / f"{name}.md"
    except Exception:  # noqa: BLE001 -- a checkpoint must never hold up a compaction
        return None


def _drop_other_generations(directory: Path, key: str, keep: str) -> None:
    """A checkpoint written for another binding generation of this thread is stale: remove it and its stamp."""
    for path in list(directory.glob(f"{key}.g*"))[:50]:
        if path.suffix in (".md", ".injected") and path.stem != keep:
            path.unlink(missing_ok=True)


def _prune(directory: Path, keep: str, now: datetime) -> None:
    horizon = now.timestamp() - PRUNE_AFTER.total_seconds()
    for path in list(directory.iterdir())[:500]:
        if path.name.split(".")[0] == keep or path.suffix not in (".md", ".injected", ".tmp"):
            continue
        try:
            if path.stat().st_mtime < horizon:
                path.unlink()
        except OSError:
            continue


def _find(directory: Path, key: str, binding: codex_binding.Binding | None) -> tuple[Path | None, bool]:
    """``(file, checked)``: the file for the binding's generation, or, when the engine could not be asked, the thread's newest file."""
    if binding is not None and binding.status != "unavailable":
        path = directory / f"{_name(key, binding.generation)}.md"
        return (path if path.is_file() else None), True
    files = [p for p in directory.glob(f"{key}.g*.md") if _GENERATION.fullmatch(p.stem.rsplit(".g", 1)[-1])]
    return (max(files, key=lambda p: p.stat().st_mtime) if files else None), False


def inject_text(session_id: object, *, now: datetime | None = None, binding: codex_binding.Binding | None = None) -> str | None:
    """The text to restore for this thread's checkpoint of its current binding generation, once; None when there is none to restore."""
    try:
        key = session_key(session_id)
        if key is None:
            return None
        now = now or datetime.now(timezone.utc)
        path, checked = _find(checkpoint_dir(), key, binding)
        if path is None:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
        found = _STAMP.search(text)
        if found is None:
            return None
        written = datetime.strptime(found[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if now - written > MAX_AGE:
            return None
        sidecar = path.with_suffix(".injected")
        if sidecar.exists() and sidecar.read_text(encoding="utf-8").strip() == found[1]:
            return None
        sidecar.write_text(found[1], encoding="utf-8")
        minutes = max(0, int((now - written).total_seconds() // 60))
        age = f"{minutes} minutes" if minutes != 1 else "1 minute"
        unchecked = "" if checked else " The engine did not answer, so the binding generation could not be checked."
        intro = (f"Checkpoint written {age} before this restore, by the PreCompact hook of this thread.{unchecked} "
                 "Treat it as a hint: the state may have changed since.\n\n")
        return intro + _cut(text, CHECKPOINT_MAX_BYTES)
    except Exception:  # noqa: BLE001 -- a restore that fails says nothing; the guidance still loads
        return None
