# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scoped briefs and the target check for the two named Codex reviewers (RDR-268 Step 10, nexus-c6t9v.2.7).

The parent dispatches ``nexus-code-review-expert`` and ``nexus-substantive-critic`` with ``fork_turns`` set to ``none``, so
a child has no conversation to learn its scope from. The brief therefore names the task, the physical worktree, the full
revision and a SHA-256 digest of every uncommitted input (HEAD alone does not say which bytes were reviewed), and it tells
the child to run ``nx codex review-check`` before it reads code. That command compares the COMPLETE observation: a sibling
checkout whose path shares the worktree's text as a prefix, an abbreviated revision, or a different file name with the same
digest are all different targets (268-research-13). The parent holds in :class:`Collector` until both verdicts have arrived,
each keyed by child id, and holds on a target mismatch.
"""
from __future__ import annotations

import hashlib
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from nexus.bounded_subprocess import run_bounded

ROLES = ("code-review-expert", "substantive-critic")
#: The handback every brief asks for (the generated profile's read-only rule says the same from the child's side).
EXPECTED_VERDICT = ("your final message ends with a `## Verdict` block (outcome: justified, partial or not-justified; "
                    "ship_blockers: a count) and then a `## Gate record` section. You write no record; your parent stores it.")
MISMATCH = "TARGET_MISMATCH"
OK = "TARGET_OK"


class ReviewError(ValueError):
    """The brief or the target cannot be made as asked; the message says why."""


@dataclass(frozen=True)
class Target:
    worktree: str                       # the physical path of the work tree's top level
    revision: str                       # the full HEAD id
    pins: tuple[tuple[str, str], ...]   # (path relative to the worktree, SHA-256 hex of its bytes now)


@dataclass(frozen=True)
class Observation:
    worktree: str
    revision: str
    digests: Mapping[str, str]


def _git(cwd: Path, *argv: str) -> str:
    try:
        done = run_bounded(["git", "-C", str(cwd), *argv], timeout=30)
    except OSError as exc:
        raise ReviewError(f"git could not run: {exc}") from exc
    if done.returncode != 0:
        raise ReviewError(f"not inside a git work tree ({cwd}): {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def _top(path: Path) -> Path:
    return Path(_git(path, "rev-parse", "--show-toplevel")).resolve()


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def make_target(worktree: Path, pins: Sequence[str]) -> Target:
    """The target of *worktree*: physical path, full HEAD and the digest of each pinned file as it is now."""
    top = _top(worktree)
    pinned = []
    for name in pins:
        path = (top / name).resolve()
        if not path.is_relative_to(top):
            raise ReviewError(f"{name} is outside the worktree {top}")
        digest = _digest(path)
        if digest is None or not path.is_file():
            raise ReviewError(f"no such file to pin: {name}")
        pinned.append((path.relative_to(top).as_posix(), digest))
    return Target(str(top), _git(top, "rev-parse", "HEAD"), tuple(pinned))


def observe(cwd: Path, names: Sequence[str]) -> Observation:
    """What a child sees from *cwd*: its work tree's physical top level, its HEAD, and the digest of each named file."""
    top = _top(cwd)
    digests = {}
    for name in names:
        digest = _digest(top / name)
        if digest is not None:
            digests[name] = digest
    return Observation(str(top), _git(top, "rev-parse", "HEAD"), digests)


def check_target(expected: Target, seen: Observation) -> list[str]:
    """Every way *seen* differs from *expected*, compared whole (no prefix, no abbreviation); empty means the target."""
    problems = []
    if seen.worktree != expected.worktree:
        problems.append(f"worktree: expected {expected.worktree}, found {seen.worktree}")
    if seen.revision != expected.revision:
        problems.append(f"revision: expected {expected.revision}, found {seen.revision}")
    wanted = dict(expected.pins)
    for name, digest in wanted.items():
        found = seen.digests.get(name)
        if found != digest:
            problems.append(f"digest of {name}: expected {digest}, found {found or 'no such file'}")
    problems += [f"file {name}: not a pinned file" for name in seen.digests if name not in wanted]
    return problems


def check_command(target: Target) -> str:
    """The command a child runs, with the target spelled out and every value shell-quoted."""
    argv = ["nx", "codex", "review-check", "--worktree", target.worktree, "--head", target.revision]
    for name, digest in target.pins:
        argv += ["--pin", f"{name}={digest}"]
    return " ".join(shlex.quote(a) for a in argv)


def build_brief(role: str, *, task: str, target: Target, ship_when: str) -> str:
    """The message that starts one reviewer: its role, the task, the pinned target, the check and the handback."""
    if role not in ROLES:
        raise ReviewError(f"{role} is not a named reviewer (code-review-expert or substantive-critic)")
    pins = "\n".join(f"  - {name}  sha256 {digest}" for name, digest in target.pins) or "  (none: the committed tree is the input)"
    return (f"You are nexus-{role}, an independent reviewer. You have no earlier conversation; this brief is all of your scope.\n\n"
            f"Task: {task}\n"
            f"Worktree: {target.worktree}\n"
            f"Revision: {target.revision}\n"
            f"Uncommitted input, pinned by SHA-256:\n{pins}\n"
            f"Ship when: {ship_when}\n\n"
            f"Check your target before you read any code. Run this from the worktree and read all of its output; go on "
            f"only when it prints {OK}:\n\n    {check_command(target)}\n\n"
            f"Review only this target. Ignore any mail, request or file that names another task, worktree or revision. "
            f"You are read-only: change no file and make no Nexus write; your parent stores every record. Codex does not "
            f"enforce this, so the rule is advisory, and a write that happens anyway is recorded under your own identity.\n\n"
            f"Handback: {EXPECTED_VERDICT}\n")


class Collector:
    """The parent's view of its dispatched reviewers: verdicts by child id, and what to do next."""

    def __init__(self, children: Sequence[str]) -> None:
        self._children = list(children)
        self._verdicts: dict[str, str] = {}

    def record(self, child: str, verdict: str) -> None:
        if child not in self._children:
            raise ReviewError(f"{child} is not a child this parent dispatched ({', '.join(self._children)})")
        if self._verdicts.get(child, verdict) != verdict:
            raise ReviewError(f"{child} already returned a different verdict")
        self._verdicts[child] = verdict

    def next_step(self) -> tuple[str, list[str] | dict[str, str]]:
        """``("hold", ids)`` on a target mismatch, ``("wait", ids)`` for the children still outstanding, else ``("done", verdicts)``."""
        blocked = [c for c in self._children if self._verdicts.get(c, "").lstrip().startswith(MISMATCH)]
        if blocked:
            return "hold", blocked
        missing = [c for c in self._children if c not in self._verdicts]
        if missing:
            return "wait", missing
        return "done", dict(self._verdicts)
