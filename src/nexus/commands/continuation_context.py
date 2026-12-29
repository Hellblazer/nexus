# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``nx command-context continuation`` prints: the working-state helpers and the command body.

Split out of :mod:`nexus.commands.command_context` (size cap, nexus-od6ju.2). The click command stays on the
``command_context`` group. git, gh, nx and bd run through that module's ``_check_output`` and ``_run_bd``, so there is one
subprocess funnel for every preamble and one seam for a test to stub.

A caller that will kill this command at a bound says so in the environment (nexus-od6ju.2; a variable, not a flag, so a
newer caller of an older nx does not die on an unknown option):

``NX_CONTINUATION_BUDGET_S``
    Seconds the caller allows. No child is started that the budget cannot pay for, each child's timeout is what is left
    (less a margin, never more than the preambles' own bound), a section that ran out of time says so, and the command
    exits 0 inside the budget. stderr gets ``continuation-started {at}`` first, one ``continuation-child`` line as each
    child starts and as it ends, and last one ``continuation-timings {section: seconds}`` line. Those lines carry command
    names and numbers only.
``NX_CONTINUATION_DEADLINE``
    Wall-clock second (epoch) the caller wants the output by. The caller counts from the spawn and this command from the
    start of its body, so the budget is cut to what is left of the deadline: a slow startup comes out of it.
``NX_CONTINUATION_FOR=checkpoint``
    The compaction checkpoint: only the sections it keeps, each printed as soon as it finishes (the checkpoint sorts them
    itself), ``bd`` allowed the whole of what is left of the budget, and no handoff target (nothing under
    ``continuations/`` is created or pruned).

With none set the output is the same as without this. Every section is flushed as it is printed, so a caller that kills
the command keeps what finished. git, gh and bd run at the same time as each other. Outside checkpoint mode the print
order is fixed, and the budget covers the working-state, ``bd`` and memory-title children only: the commit-scope audit,
the handoff target and the feedback-memory lookup run their own commands under their own bounds.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path

import click

from nexus.commands import command_context
from nexus.util.nx_argv import argv_off_cwd, nx_argv

BUDGET_ENV: str = "NX_CONTINUATION_BUDGET_S"
DEADLINE_ENV: str = "NX_CONTINUATION_DEADLINE"
FOR_ENV: str = "NX_CONTINUATION_FOR"
#: Seconds of the budget kept back to end a child that ran out of time, print what finished and exit.
_MARGIN_S: float = 1.0
#: With less than this to spend, a child is not started.
_FLOOR_S: float = 0.2
#: A git read gets this much whatever the budget says: the reads take milliseconds and are the working state itself, so a
#: command that began late still delivers them. Together they take no more than the total past the budget.
_GIT_MIN_S: float = 1.5
_GIT_MIN_TOTAL_S: float = 3.0
_SKIPPED: str = "- (skipped: the time budget ran out)"


class _OutOfTime(Exception):
    """A child the budget did not let run, or cut off. ``line`` is what its section says instead."""

    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


def _number_from_env(name: str) -> float | None:
    """*name* as a finite number, or ``None``: unset, or not one."""
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _budget_from_env() -> float | None:
    """Seconds this run may take from now, or ``None`` without a budget: the caller's budget, cut to what is left before
    its deadline."""
    seconds = _number_from_env(BUDGET_ENV)
    deadline = _number_from_env(DEADLINE_ENV)
    return seconds if seconds is None or deadline is None else min(seconds, deadline - time.time())


class _Run:
    """One run of the command: its budget, and what each child and section took."""

    def __init__(self, budget_s: float | None, checkpoint: bool = False) -> None:
        self.budget_s = budget_s
        self.checkpoint = checkpoint
        self.started = time.monotonic()
        self.timings: dict[str, float] = {}
        self._lock = threading.Lock()
        self._git_spare = _GIT_MIN_TOTAL_S
        if budget_s is not None:
            # Wall clock, for the caller: it knows when it spawned the command, so the difference is the startup.
            click.echo(f'continuation-started {{"at":{time.time():.3f}}}', err=True)

    def _elapsed(self) -> float:
        return time.monotonic() - self.started

    def _left(self) -> float:
        """What the budget has for a child, the margin kept back."""
        assert self.budget_s is not None
        return self.budget_s - _MARGIN_S - self._elapsed()

    def timeout(self, cap: float | None = None, floor: float = 0.0) -> float | None:
        """Seconds the next child may take, at most *cap* (the preambles' own bound by default) and at least *floor*;
        ``None`` without a budget. Raises :class:`_OutOfTime` when there is not enough for a child."""
        if self.budget_s is None:
            return None
        cap = command_context._PREAMBLE_TIMEOUT if cap is None else cap
        left = max(floor, min(cap, self._left()))
        if left < _FLOOR_S:
            raise _OutOfTime(_SKIPPED)
        return round(left, 1)

    def _report(self, label: str, start: float, **done: object) -> None:
        """One ``continuation-child`` line on stderr, which the caller keeps even when it kills the command."""
        assert self.budget_s is not None
        row = {"cmd": label, "start": round(start, 3), "remaining": round(self.budget_s - start, 3), **done}
        with self._lock:
            click.echo(f"continuation-child {json.dumps(row, separators=(',', ':'))}", err=True)

    def __call__(self, label: str, cmd: list[str], **kwargs: object) -> str:
        """``command_context._check_output(cmd)`` inside the budget. *label* names the child in the timing lines."""
        floor = min(_GIT_MIN_S, self._git_spare) if label.startswith("git ") else 0.0
        timeout = self.timeout(floor=floor)
        if timeout is None:
            return command_context._check_output(cmd, **kwargs)
        on_the_floor = self._left() < floor
        start = self._elapsed()
        self._report(label, start)
        rc: int | str = "error"
        try:
            # git, gh and `nx memory list` start no multiprocessing pool, so a cut-off child is killed at once: the
            # default kill reads the process table first, which alone can cost more than the margin (nexus-od6ju.2).
            out = command_context._check_output(cmd, timeout=timeout, spare_resource_tracker=False, **kwargs)
            rc = 0
            return out
        except subprocess.TimeoutExpired:
            rc = "timeout"
            raise _OutOfTime(f"- (timed out after {timeout:g}s)") from None
        except subprocess.CalledProcessError as exc:
            rc = exc.returncode
            raise
        finally:
            if on_the_floor:  # git reads run one after another, so nothing else is taking from it
                self._git_spare -= self._elapsed() - start
            self._report(label, start, finish=round(self._elapsed(), 3), rc=rc)

    def bd(self, label: str, heading: str, block: Callable[[float | None, Callable[[int | str], None]], list[str]]) -> list[str]:
        """A ``bd`` section: *block* takes the child's timeout (``None`` without a budget) and a callback for how the child
        ended, and returns the lines."""
        outcome: list[int | str] = []
        try:
            # Nothing waits behind bd in checkpoint mode, so it may have all that is left.
            timeout = self.timeout(math.inf if self.checkpoint else None)
        except _OutOfTime as exc:
            return [heading, exc.line]
        if timeout is None:
            return block(None, outcome.append)
        start = self._elapsed()
        self._report(label, start)
        try:
            return block(timeout, outcome.append)
        finally:
            self._report(label, start, finish=round(self._elapsed(), 3), rc=outcome[-1] if outcome else "error")

    def timed(self, section: str, work: Callable[[], list[str]]) -> list[str]:
        """*work*'s lines, with what it took recorded under *section*."""
        start = time.monotonic()
        try:
            return work()
        finally:
            self.timings[section] = round(time.monotonic() - start, 3)

    def report_timings(self) -> None:
        """The last stderr line of a budgeted run."""
        if self.budget_s is None:
            return
        timings = {**self.timings, "total": round(self._elapsed(), 3)}
        click.echo(f"continuation-timings {json.dumps(timings, separators=(',', ':'))}", err=True)


def _read(run: _Run, label: str, cmd: list[str]) -> str | None:
    """The child's stripped stdout, or ``None`` when it failed. Running out of time is not a failure: it raises."""
    try:
        return run(label, argv_off_cwd(cmd), stderr=subprocess.DEVNULL, text=True).strip()
    except _OutOfTime:
        raise
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return None


# ---------------------------------------------------------------------------
# Helpers (the handoff's target file: continuation_target.py)
# ---------------------------------------------------------------------------


def _git_working_state(cwd: Path, run: _Run) -> list[str]:
    """Return working-state bullet lines for the continuation block.

    Emits cwd, and -- when inside a git repo -- branch, HEAD, upstream, and
    ahead/behind counts.  Degrades gracefully when git is absent or cwd is
    not a repo.

    Args:
        cwd: The working directory to probe.
        run: This run's budget.

    Returns:
        List of markdown bullet lines for the ``## Working state`` section.
    """
    at = str(cwd)
    lines: list[str] = [f"- **cwd:** `{cwd}`"]
    try:
        if _read(run, "git rev-parse", ["git", "--no-optional-locks", "-C", at, "rev-parse", "--git-dir"]) is None:
            lines.append("- **branch:** (not a git repo)")
            return lines
        branch = _read(run, "git branch", ["git", "--no-optional-locks", "-C", at, "branch", "--show-current"])
        lines.append(f"- **branch:** `{'(unknown)' if branch is None else branch}`")
        head = _read(run, "git log", ["git", "--no-optional-locks", "-C", at, "log", "--oneline", "-1"])
        lines.append("- **HEAD:** (no commits)" if head is None else f"- **HEAD:** `{head}`")
        upstream = _read(run, "git rev-parse", ["git", "--no-optional-locks", "-C", at, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
        lines.append(f"- **upstream:** {'(no upstream)' if upstream is None else upstream}")
        ahead = _read(run, "git rev-list", ["git", "--no-optional-locks", "-C", at, "rev-list", "--count", "@{u}..HEAD"])
        behind = None if ahead is None else _read(run, "git rev-list", ["git", "--no-optional-locks", "-C", at, "rev-list", "--count", "HEAD..@{u}"])
        lines.append("- **ahead/behind:** ? / ?" if behind is None else f"- **ahead/behind:** {ahead} / {behind}")
    except _OutOfTime as exc:
        lines.append(exc.line)
    return lines


def _git_uncommitted_block(cwd: Path, run: _Run) -> list[str]:
    """Return the ### Uncommitted block lines (git status --short, head 20).

    Args:
        cwd: The working directory to probe.
        run: This run's budget.

    Returns:
        List starting with ``"### Uncommitted"`` followed by status lines or
        a fallback.
    """
    header = "### Uncommitted"
    try:
        output = _read(run, "git status", ["git", "--no-optional-locks", "-C", str(cwd), "status", "--short"])
    except _OutOfTime as exc:
        return [header, exc.line]
    if output is None:
        return [header, "(no git status)"]
    lines = output.splitlines()[:20]
    return [header] + lines if lines else [header, "(clean)"]


def _git_recent_commits_block(cwd: Path, run: _Run) -> list[str]:
    """Return the ### Recent commits block lines (git log --oneline -10).

    Args:
        cwd: The working directory to probe.
        run: This run's budget.

    Returns:
        List starting with ``"### Recent commits (last 10 on this branch)"``
        followed by commit lines or a fallback.
    """
    header = "### Recent commits (last 10 on this branch)"
    try:
        output = _read(run, "git log", ["git", "--no-optional-locks", "-C", str(cwd), "log", "--oneline", "-10"])
    except _OutOfTime as exc:
        return [header, exc.line]
    lines = (output or "").splitlines()
    return [header] + lines if lines else [header, "(no log)"]


def _git_open_prs_block(cwd: Path, branch: str, run: _Run) -> list[str]:
    """Return open-PR lines for *branch* via ``gh pr list``.

    Falls back to ``(gh not installed)`` when gh is absent.

    Args:
        cwd: Working directory for the gh subprocess.
        branch: Branch name to query.
        run: This run's budget.

    Returns:
        List starting with ``"### Open PRs from this branch"``.
    """
    header = "### Open PRs from this branch"
    try:
        if _read(run, "gh --version", ["gh", "--version"]) is None:
            return [header, "(gh not installed)"]
        output = run(
            "gh pr list",
            argv_off_cwd([
                "gh", "pr", "list",
                "--head", branch,
                "--state", "open",
                "--json", "number,title,baseRefName",
                "--jq", '.[] | "PR #\\(.number) -> \\(.baseRefName): \\(.title)"',
            ]),
            cwd=str(cwd),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except _OutOfTime as exc:
        return [header, exc.line]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(none)"]
    lines = output.splitlines()[:5]
    return [header] + lines if lines else [header, "(none)"]


_READY_HEADING: str = "### Ready beads (top 10)"


def _ready_beads_block(cwd: Path, timeout: float | None = None,
                       status: Callable[[int | str], None] | None = None) -> list[str]:
    """Return ready-beads lines via ``bd ready --limit=10`` (head 25).

    Args:
        cwd: Working directory for the bd subprocess.
        timeout: Seconds ``bd`` may take; ``None`` is the preambles' own bound.
        status: Told how ``bd`` ended.

    Returns:
        List starting with ``"### Ready beads (top 10)"``.
    """
    output, note = command_context._run_bd(
        ["ready", "--limit=10"], cwd, command_context._PREAMBLE_TIMEOUT if timeout is None else timeout, status)
    if note:
        return [_READY_HEADING, f"- ({note})"]
    lines = output.splitlines()[:25] if output else []
    return [_READY_HEADING] + lines if lines else [_READY_HEADING, "- (none)"]


def _nx_memory_titles_block(repo: str, run: _Run | None = None) -> list[str]:
    """Return nx-memory title lines for the ``<repo>_active`` project.

    Shells to ``nx memory list --project <repo>_active``.

    Args:
        repo: The RAW repo basename (``cwd.name``), matching the
            ``<basename>_active`` convention that ``session_start_hook`` uses
            (``os.path.basename(os.path.realpath(cwd))``).  NOT the sanitized
            slug: the sanitized form is only for the on-disk handoff filename.
            (The original continuation shell left ``$REPO`` unset, so it
            queried the prefixless ``_active`` project; routing the real
            basename here is the intended fix.)
        run: This run's budget; ``None`` is no budget.

    Returns:
        List starting with the heading.
    """
    proj_active = f"{repo}_active"
    header = f"### nx memory ({proj_active}) titles"
    try:
        output = _read(run or _Run(None), "nx memory list", nx_argv("memory", "list", "--project", proj_active))
    except _OutOfTime as exc:
        return [header, exc.line]
    lines = [] if output is None or output == "No entries found." else output.splitlines()[:15]
    return [header] + lines if lines else [header, "(no active-project memory)"]


def _feedback_memories_block(cwd: Path) -> list[str]:
    """Return feedback-memory filenames from the Claude Code auto-memory dir.

    The directory is the one ``nexus._hook_runtime.memory_dir.memory_dir`` finds (RDR-238 S-10):
    ``autoMemoryDirectory`` when set, else ``<config dir>/projects/<key>/memory`` keyed on the
    PRIMARY checkout, with ``$CLAUDE_CONFIG_DIR`` honoured.  Lists ``feedback_*`` files in it, head 10.

    Args:
        cwd: The working directory (absolute path).

    Returns:
        List starting with ``"### Feedback memories (auto-memory dir, if present)"``.
    """
    header = "### Feedback memories (auto-memory dir, if present)"
    from nexus._hook_runtime.memory_dir import memory_dir  # noqa: PLC0415 — deferred: the one directory rule lives in the stdlib-only hook module, shared with `nx memory curate` (RDR-238 S-10)

    try:
        proj_dir = memory_dir(cwd)
        if proj_dir is not None:
            files = sorted(
                p.name
                for p in proj_dir.iterdir()
                if p.name.startswith("feedback_")
            )[:10]
            if files:
                return [header] + [f"- {f}" for f in files]
        return [header, "(none; auto-memory not configured for this repo)"]
    except OSError:
        return [header, "(none; auto-memory not configured for this repo)"]


def _current_branch(cwd: Path, run: _Run) -> str:
    """Return current git branch name, or ``"no-branch"`` on failure.

    Args:
        cwd: Directory to probe.
        run: This run's budget.

    Returns:
        Branch string or ``"no-branch"``.
    """
    return _read(run, "git branch", ["git", "--no-optional-locks", "-C", str(cwd), "branch", "--show-current"]) or "no-branch"


# ---------------------------------------------------------------------------
# The command body
# ---------------------------------------------------------------------------


def _emit(lines: list[str]) -> None:
    """Print one section and flush it: a caller that kills the command keeps it."""
    for line in lines:
        print(line)
    print(end="", flush=True)


def run_continuation(args: tuple[str, ...], requested: Path | None) -> None:
    """Print the continuation context for *args* (the topic words) and *requested* (a restart's named handoff file)."""
    checkpoint = os.environ.get(FOR_ENV) == "checkpoint"
    run = _Run(_budget_from_env(), checkpoint)
    cwd = Path.cwd()
    topic = " ".join(args).strip()

    branch_skip = ""
    try:
        branch = run.timed("current-branch", lambda: [_current_branch(cwd, run)])[0]
    except _OutOfTime as exc:
        branch, branch_skip = "", exc.line

    # One thread each for git, gh and bd: the children of one program run one after another, the programs together.
    pools = {name: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"continuation-{name}")
             for name in ("vcs", "forge", "tracker")}

    def submit(pool: str, section: str, work: Callable[[], list[str]]) -> Future[list[str]]:
        return pools[pool].submit(run.timed, section, work)

    try:
        working = submit("vcs", "working-state", lambda: _git_working_state(cwd, run))
        uncommitted = submit("vcs", "uncommitted", lambda: _git_uncommitted_block(cwd, run))
        commits = submit("vcs", "commits", lambda: _git_recent_commits_block(cwd, run))
        prs = submit("forge", "open-prs", lambda: (
            ["### Open PRs from this branch", branch_skip] if branch_skip else _git_open_prs_block(cwd, branch, run)))
        in_progress = submit("tracker", "in-progress-beads", lambda: run.bd(
            "bd list", "### In-progress beads", lambda timeout, status: command_context.beads_block(
                cwd, ["--status=in_progress", "--limit=10"], "### In-progress beads", timeout, status)))

        if checkpoint:
            _emit(["## Working state", ""])
            _emit([*working.result(), ""])
            # Each as it finishes, so that a kill takes only what was still running: the checkpoint sorts them itself.
            for section in as_completed((uncommitted, prs, commits, in_progress)):
                _emit([*section.result(), ""])
            return

        ready = submit("tracker", "ready-beads", lambda: run.bd(
            "bd ready", _READY_HEADING, lambda timeout, status: _ready_beads_block(cwd, timeout, status)))

        from nexus.commands.commit_scope_block import commit_scope_audit_block  # noqa: PLC0415 — command-local import (the project's audit text)
        from nexus.commands.continuation_target import continuation_target  # noqa: PLC0415 — command-local import

        started = time.monotonic()
        target = continuation_target(requested)
        run.timings["target"] = round(time.monotonic() - started, 3)

        title = topic or f"current branch {branch or '(unknown)'}"
        _emit([f"**Target file:** `{target.path}`", "", f"**Topic:** {title}", ""])
        _emit(["## Working state", ""])
        _emit([*working.result(), ""])
        # After the working state: the compaction checkpoint keeps the lines before the first ``###`` heading first.
        _emit(commit_scope_audit_block(cwd))
        for section in (uncommitted, commits, prs, in_progress, ready):
            _emit([*section.result(), ""])
        # Raw basename, not repo_safe: the <basename>_active memory project follows
        # session_start_hook's unsanitized basename convention (repo_safe is only
        # for the handoff filename).
        _emit([*run.timed("memory-titles", lambda: _nx_memory_titles_block(cwd.name, run)), ""])

        def feedback() -> list[str]:
            try:
                run.timeout()
            except _OutOfTime as exc:
                return ["### Feedback memories (auto-memory dir, if present)", exc.line]
            return _feedback_memories_block(cwd)

        _emit([*run.timed("feedback-memories", feedback), ""])
        # Last, under its own heading: the compaction checkpoint omits it.
        _emit(list(target.lines))
    finally:
        for pool in pools.values():
            pool.shutdown(wait=True, cancel_futures=True)
        run.report_timings()
