# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The checkpoint's side of ``nx command-context continuation`` (nexus-od6ju.3).

``compact_checkpoint.py`` runs that command under a bound and kills it at the end. This module holds what follows from
that: the environment the command runs under, what is kept of its output, which sections a cut-off run still holds, and
what the probe line records about where the time went.

The environment is the contract with the command (variables, not flags: an ``nx`` older than this plugin ignores them
instead of dying on an unknown option). Such an ``nx`` still delivers what it printed before the kill: ``nx`` line-buffers
its stdout at CLI entry. ``PYTHONUNBUFFERED`` is set for anything on the way that does not. A command that reads the
variables writes to stderr ``continuation-started {at}`` when its body begins, ``continuation-child {json}`` as each of
its own children starts and ends, and last ``continuation-timings {section: seconds}``. Only names and numbers from those
lines are logged, never their other text: the log takes no content and no paths.

Standard library only: a plugin hook script runs where the ``nexus`` package may not import.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass

#: Seconds between the budget the command is given and the moment it is killed: what it needs to print and exit.
KILL_GRACE_S = 2.0
#: Subsections of the continuation output that are not kept: the same-event SessionStart
#: group (session_context.py) already injects ready beads and memory titles, and
#: MEMORY.md is loaded.
OMIT_SECTIONS = ("### Ready beads", "### nx memory", "### Feedback memories", "### Commit-scope audit",
                 "### Continuation file")
#: Kept subsections, in file order after the board entry. A hard cut takes the tail.
KEEP_ORDER = ("### In-progress beads", "### Uncommitted", "### Open PRs", "### Recent commits")
#: A section body that says the command did not get to it: not the section.
_NOT_RUN = ("- (timed out", "- (bd timed out", "- (skipped")
_TIMINGS = "continuation-timings "
_CHILD = "continuation-child "
_STARTED = re.compile(r'(?m)^continuation-started \{"at":(\d{1,12}\.\d{1,6})\}\s*$')
_SECTION_NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_CHILD_NAME = re.compile(r"^[a-z][a-z0-9 -]{0,31}$")


class Outcome(str):
    """A verb's outcome for the probe line; ``detail`` follows it, past the outcome's own length cap."""

    detail: str = ""


def shape_state(state: str) -> str:
    """The continuation output reordered for a cut from the tail, minus what is not kept.

    Drops the skill's ``**Target file:**`` and ``**Topic:**`` lines (a stray handoff-write cue)
    and the omitted subsections, and puts the kept ones in ``KEEP_ORDER``; the lines before
    the first ``### `` heading (cwd, branch, HEAD) stay first.
    """
    lines = [ln for ln in state.splitlines(keepends=True) if not ln.startswith(("**Target file:**", "**Topic:**"))]
    pieces = re.split(r"(?m)^(?=### )", "".join(lines))
    preamble = pieces[0] if pieces and not pieces[0].startswith("### ") else ""
    preamble = re.sub(r"(?m)^## Working state\s*\n", "", preamble).strip()
    sections = [p for p in pieces if p.startswith("### ") and not p.startswith(OMIT_SECTIONS)]
    ordered: list[str] = []
    for prefix in KEEP_ORDER:
        ordered += [p for p in sections if p.startswith(prefix)]
    ordered += [p for p in sections if not p.startswith(KEEP_ORDER)]
    return "\n\n".join(x for x in [preamble, *(p.strip() for p in ordered)] if x)


def _timings(stderr: str) -> dict[str, float] | None:
    """The command's last timings line as ``{section: seconds}``, or ``None`` when it wrote none."""
    for line in reversed(stderr.splitlines()):
        if not line.startswith(_TIMINGS):
            continue
        try:
            row = json.loads(line[len(_TIMINGS):])
        except ValueError:
            return None
        if not isinstance(row, dict):
            return None
        return {k: v for k, v in row.items() if _SECTION_NAME.match(k) and _number(v)}
    return None


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _children(stderr: str) -> tuple[list[str], list[str]]:
    """``(rows, unfinished)``: each child as ``name@start+seconds:rc``, those that ended first and in that order, then
    those the command was still waiting on (``name@start+:?``); and the names of the latter."""
    ended: list[str] = []
    running: list[tuple[str, float]] = []
    for line in stderr.splitlines():
        if not line.startswith(_CHILD):
            continue
        try:
            row = json.loads(line[len(_CHILD):])
            name, start = row["cmd"], row["start"]
            if not (_CHILD_NAME.match(name) and _number(start)):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        name = name.replace(" ", "-")
        if "rc" not in row:
            running.append((name, start))
            continue
        for i, (waiting, began) in enumerate(running):
            if waiting == name and began == start:
                del running[i]
                break
        rc, finish = row["rc"], row.get("finish")
        how = rc if (_number(rc) and isinstance(rc, int)) or rc in ("timeout", "error", "missing") else "?"
        took = f"{finish - start:.1f}" if _number(finish) else ""
        ended.append(f"{name}@{start:.1f}+{took}:{how}")
    return ended + [f"{name}@{start:.1f}+:?" for name, start in running], [name for name, _ in running]


def _present(state: str, heading: str) -> bool:
    """True when *state* holds *heading* and at least one line under it that is not the command saying it ran out of
    time."""
    lines = state.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(heading):
            following = lines[i + 1] if i + 1 < len(lines) else ""
            return bool(following.strip()) and not following.startswith(("### ", *_NOT_RUN))
    return False


def incomplete_note(error: str, state: str, headings: tuple[str, ...]) -> str:
    """The note for a run that was cut off: which sections of the working state arrived and which did not.
    *state* is the command's output with any half-written last line removed; *headings* are the ``###`` sections the
    checkpoint keeps, the working state itself being the lines above them."""
    found = {"working state": any(ln.startswith("- **branch:**") for ln in state.splitlines())}
    for heading in headings:
        name = heading.removeprefix("### ")
        found[name[:1].lower() + name[1:]] = _present(state, heading)
    present = ", ".join(n for n, there in found.items() if there) or "none"
    missing = ", ".join(n for n, there in found.items() if not there) or "none"
    return f"[working state incomplete: {error}; present: {present}; missing: {missing}]\n"


def _load() -> str:
    try:
        return ",".join(f"{v:.2f}" for v in os.getloadavg())
    except (AttributeError, OSError):  # Windows has none
        return "-"


def _cwd_kind(cwd: str | None) -> str:
    """``primary`` or ``linked`` checkout, or ``other``."""
    dot_git = os.path.join(cwd or "", ".git")
    if cwd and os.path.isdir(dot_git):
        return "primary"
    return "linked" if cwd and os.path.isfile(dot_git) else "other"


@dataclass
class Capture:
    """One run of the command: the bound it is killed at, how long the hook had run before it, and what it left."""

    timeout: float = 0.0
    before_s: float = 0.0
    stderr: str = ""
    timed_out: bool = False
    seconds: float = 0.0
    spawned_at: float = 0.0  # wall clock
    started: float = 0.0  # monotonic
    printed: bool = False
    older_nx: bool = False

    def start(self) -> dict[str, str]:
        """The environment for the child that is about to be spawned."""
        self.spawned_at, self.started = time.time(), time.monotonic()
        budget = max(0.0, self.timeout - KILL_GRACE_S)
        return {**os.environ, "NX_CONTINUATION_BUDGET_S": f"{budget:.1f}",
                "NX_CONTINUATION_DEADLINE": f"{self.spawned_at + budget:.3f}",
                "NX_CONTINUATION_FOR": "checkpoint", "PYTHONUNBUFFERED": "1"}

    def ended(self, stderr: str, cut: bool = False) -> None:
        self.stderr, self.timed_out, self.seconds = stderr, cut, time.monotonic() - self.started

    def finished(self) -> bool:
        """True when the command was killed after writing its timings, which it does after its last section: its output
        is all there, however long the process then took to end."""
        return self.timed_out and _timings(self.stderr) is not None

    def whole(self, state: str) -> str:
        """*state*, the command's stdout, without a half-written last line when the command was cut off: half a heading
        would otherwise read as a section of its own."""
        self.printed, self.older_nx = bool(state.strip()), "**Target file:**" in state  # checkpoint mode prints no target
        return state[:state.rfind("\n") + 1] if self.timed_out else state

    def note(self, error: str, state: str, has_beads: bool) -> str:
        """What the checkpoint says about a run that ended in *error*."""
        if not self.timed_out:
            return f"[working state incomplete: {error}]\n"
        return incomplete_note(error, state, tuple(h for h in KEEP_ORDER if has_beads or h != "### In-progress beads"))

    def _startup(self) -> str:
        """Seconds from the spawn to the start of the command's body; else what its silence shows."""
        began = _STARTED.search(self.stderr)
        if began and self.spawned_at:
            return f"{max(0.0, float(began.group(1)) - self.spawned_at):.1f}"
        if self.older_nx:
            return "older-nx"
        # an nx that reads the variables says it began before it prints anything, so this one never began, or an older
        # one was stopped before its first line
        return "no-output" if self.spawned_at and not self.printed else "-"

    def outcome(self, text: str, cwd: str | None) -> Outcome:
        """*text* with what the probe line adds about this run. The children come last: they are the long part, and the
        line is cut from the tail."""
        rows, unfinished = _children(self.stderr)
        timings = _timings(self.stderr)
        parts = [f"load={_load()}", f"startup_s={self._startup()}", f"continuation_s={self.seconds:.1f}",
                 f"given_s={self.timeout:.1f}", f"before_s={self.before_s:.1f}", f"cwd={_cwd_kind(cwd)}"]
        if unfinished:
            parts.append(f"unfinished={','.join(unfinished)}")
        parts.append("timings=-" if timings is None else f"timings={json.dumps(timings, separators=(',', ':'))}")
        if rows:
            parts.append(f"children={','.join(rows)}")
        outcome = Outcome(text)
        outcome.detail = " ".join(parts)
        return outcome
