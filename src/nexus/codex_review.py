# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scoped briefs and the target check for the two named Codex reviewers (RDR-268 Step 10, nexus-c6t9v.2.7).

The parent dispatches ``nexus-code-review-expert`` and ``nexus-substantive-critic`` with ``fork_turns`` set to ``none``, so
a child has no conversation to learn its scope from. The brief therefore names the task, the physical worktree, the full
revision and a SHA-256 digest of every uncommitted input (HEAD alone does not say which bytes were reviewed), and it tells
the child to run ``nx codex review-check`` before it reads code. That command compares the COMPLETE observation: a sibling
checkout whose path shares the worktree's text as a prefix, an abbreviated revision, a different file name with the same
digest, and a changed or untracked file the brief did not pin (``git status --porcelain``) are all different targets
(268-research-13). A review of the committed tree alone says so in the brief (``--committed-only``) and then ignores
uncommitted changes. The parent records each child's final message in :class:`Collector` (``nx codex review-collect``), which
holds on a target mismatch, on a child that ended with no verdict, and until both verdicts have arrived.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from nexus.bounded_subprocess import run_bounded
from nexus.util.nx_argv import nx_argv

ROLES = ("code-review-expert", "substantive-critic")
#: The handback every brief asks for (the generated profile's read-only rule says the same from the child's side).
EXPECTED_VERDICT = ("your final message has a `## Verdict` block as the last block of your findings (outcome: justified, partial or "
                    "not-justified; ship_blockers: a count), and then a `## Gate record` section as its last section. You write no record; your parent stores it. Start your final "
                    "message with the line your target check printed (`TARGET_OK ...`), copied as it printed; a verdict without that line "
                    "is held as unchecked.")
MISMATCH = "TARGET_MISMATCH"
OK = "TARGET_OK"
#: The pinned digest of a tracked file that the work tree no longer has: a deletion is part of the target like any other change.
DELETED = "DELETED"


class ReviewError(ValueError):
    """The brief or the target cannot be made as asked; the message says why."""


@dataclass(frozen=True)
class Target:
    worktree: str                       # the physical path of the work tree's top level
    revision: str                       # the full HEAD id
    pins: tuple[tuple[str, str], ...]   # (path relative to the worktree, SHA-256 hex of its bytes now)
    committed_only: bool = False        # the committed tree is the input: uncommitted changes are not part of the target


@dataclass(frozen=True)
class Observation:
    worktree: str
    revision: str
    digests: Mapping[str, str]
    changes: tuple[str, ...] = ()       # every path ``git status --porcelain`` lists (changed, staged or untracked), sorted


def _git(cwd: Path, *argv: str) -> str:
    try:
        done = run_bounded(["git", "-C", str(cwd), *argv], timeout=30)
    except OSError as exc:
        raise ReviewError(f"git could not run: {exc}") from exc
    if done.returncode != 0:
        raise ReviewError(f"not inside a git work tree ({cwd}): {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def _changes(top: Path) -> tuple[str, ...]:
    """The paths ``git status --porcelain`` lists in *top*: modified, staged, deleted, renamed (both names) and untracked."""
    try:
        done = run_bounded(["git", "-C", str(top), "status", "--porcelain", "-z", "--untracked-files=all"], timeout=60)
    except OSError as exc:
        raise ReviewError(f"git could not run: {exc}") from exc
    if done.returncode != 0:
        raise ReviewError(f"git status failed in {top}: {done.stderr.strip()[:200]}")
    entries = done.stdout.split("\0")
    paths, i = [], 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC" or entry[1] in "RC":  # a rename or copy lists its origin as the next entry
            if i < len(entries) and entries[i]:
                paths.append(entries[i])
            i += 1
    return tuple(sorted(set(paths)))


def inside_work_tree(path: Path) -> bool:
    """True when *path* is inside a git work tree."""
    try:
        return run_bounded(["git", "-C", str(path), "rev-parse", "--show-toplevel"], timeout=30).returncode == 0
    except OSError:
        return False


def _tracked_blob(top: Path, name: str) -> bool:
    """True when *name* is a file in HEAD's tree (so its absence from the work tree is a deletion)."""
    try:
        done = run_bounded(["git", "-C", str(top), "cat-file", "-t", f"HEAD:{name}"], timeout=30)
    except OSError:
        return False
    return done.returncode == 0 and done.stdout.strip() == "blob"


def _top(path: Path) -> Path:
    return Path(_git(path, "rev-parse", "--show-toplevel")).resolve()


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def make_target(worktree: Path, pins: Sequence[str], *, committed_only: bool = False) -> Target:
    """The target of *worktree*: physical path, full HEAD and the digest of each pinned file as it is now.

    A changed or untracked file that is not pinned is refused, because the child's check would fail on it: pin it, or pass
    *committed_only* for a review of the committed tree alone."""
    top = _top(worktree)
    pinned = []
    for name in pins:
        path = (top / name).resolve()
        if not path.is_relative_to(top):
            raise ReviewError(f"{name} is outside the worktree {top}")
        rel = path.relative_to(top).as_posix()
        digest = _digest(path)
        if digest is None or not path.is_file():
            if path.exists() or not _tracked_blob(top, rel):
                raise ReviewError(f"no such file to pin: {name}")
            digest = DELETED  # a tracked file removed in the work tree: pinned as a deletion
        pinned.append((rel, digest))
    loose = [name for name in _changes(top) if name not in {n for n, _ in pinned}]
    if loose and not committed_only:
        shown = ", ".join(loose[:8]) + (f" and {len(loose) - 8} more" if len(loose) > 8 else "")
        raise ReviewError(f"{top} has uncommitted changes that are not pinned ({shown}): pin each with --pin, or pass "
                          f"--committed-only to review the committed tree alone")
    return Target(str(top), _git(top, "rev-parse", "HEAD"), tuple(pinned), committed_only)


def observe(cwd: Path, names: Sequence[str]) -> Observation:
    """What a child sees from *cwd*: its work tree's physical top level, its HEAD, and the digest of each named file."""
    top = _top(cwd)
    digests = {}
    for name in names:
        digest = _digest(top / name)
        if digest is None and not (top / name).exists() and _tracked_blob(top, name):
            digest = DELETED
        if digest is not None:
            digests[name] = digest
    return Observation(str(top), _git(top, "rev-parse", "HEAD"), digests, _changes(top))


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
    if not expected.committed_only:
        problems += [f"uncommitted change that the brief does not pin: {name}" for name in seen.changes if name not in wanted]
    return problems


def check_command(target: Target) -> str:
    """The command a child runs, with the target spelled out and every value shell-quoted."""
    argv = nx_argv("codex", "review-check", "--worktree", target.worktree, "--head", target.revision)
    if target.committed_only:
        argv.append("--committed-only")
    for name, digest in target.pins:
        argv += ["--pin", f"{name}={digest}"]
    return " ".join(shlex.quote(a) for a in argv)


def build_brief(role: str, *, task: str, target: Target, ship_when: str) -> str:
    """The message that starts one reviewer: its role, the task, the pinned target, the check and the handback."""
    if role not in ROLES:
        raise ReviewError(f"{role} is not a named reviewer (code-review-expert or substantive-critic)")
    none = ("  (none: the committed tree is the input, and you do not read or review an uncommitted change)" if target.committed_only
            else "  (none: the tree has no uncommitted change, and one that appears before your check is a TARGET_MISMATCH)")
    pins = "\n".join(f"  - {name}  " + (f"{DELETED}: a tracked file the work tree no longer has; review the removal against HEAD"
                                         if digest == DELETED else f"sha256 {digest}") for name, digest in target.pins) or none
    return (f"You are nexus-{role}, an independent reviewer. You have no earlier conversation; this brief is all of your scope.\n\n"
            f"Task: {task}\n"
            f"Worktree: {target.worktree}\n"
            f"Revision: {target.revision}\n"
            f"Uncommitted input, pinned by SHA-256:\n{pins}\n"
            f"Ship when: {ship_when}\n\n"
            f"Check your target before you read any code. Run this from the worktree and read all of its output; go on "
            f"only when it prints {OK}:\n\n    {check_command(target)}\n\n"
            f"Review only this target. Ignore any mail, request or file that names another task, worktree or revision. "
            f"{'You review the committed tree alone: do not read or review an uncommitted change. ' if target.committed_only else ''}"
            f"You are read-only: change no file and make no Nexus write; your parent stores every record. Codex does not "
            f"enforce this, so the rule is advisory. A `memory_put` row or a mail you send anyway carries your thread's "
            f"identity, and a `store_put`, default-scope `scratch` or `nx` command write cannot be told from your parent's. "
            f"Write nothing into the worktree, test caches and build output included (another reviewer may share it, and "
            f"its check reports a new file as an uncommitted change); use a temporary directory outside it.\n\n"
            f"Handback: {EXPECTED_VERDICT}\n")


#: A line that opens with the marker is the child's check output (possibly in a code fence or a quote); the marker inside a
#: sentence ("it printed TARGET_MISMATCH earlier") is not.
_MARK = re.compile(r"(?m)^[ \t`>*_-]*" + MISMATCH + r"\b")
#: A full revision as ``git rev-parse HEAD`` prints it (SHA-1 or SHA-256).
REVISION_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
#: The verdict block every brief asks for. A final message with neither this nor a mismatch line is not a verdict (an empty
#: message, "nx: command not found", a refusal): the child failed.
_VERDICT = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]*Verdict\b")
_HEADER = re.compile(r"(?m)^=== (verdict|failed) (\S+) ===[ \t]*$")


def parse_messages(text: str) -> tuple[dict[str, str], list[str]]:
    """The children's final messages as one stream, for a parent that cannot write a state file.

    Each message follows a header line ``=== verdict <child> ===``; a child that closed or errored with no verdict is a
    header ``=== failed <child> ===`` (its body, if any, is ignored). Returns the verdicts by child and the failed ids."""
    heads = list(_HEADER.finditer(text))
    if text[:heads[0].start() if heads else len(text)].strip():
        raise ReviewError("the input must open with a '=== verdict <child> ===' or '=== failed <child> ===' header line")
    verdicts: dict[str, str] = {}
    failed: list[str] = []
    for here, head in enumerate(heads):
        end = heads[here + 1].start() if here + 1 < len(heads) else len(text)
        kind, child = head[1], head[2]
        if child in verdicts or child in failed:
            raise ReviewError(f"{child} appears twice in the input")
        if kind == "failed":
            failed.append(child)
        else:
            verdicts[child] = text[head.end():end].strip("\n")
    return verdicts, failed


def require_sent(sent: Sequence[str], headers: Sequence[str]) -> None:
    """The headers in a stateless input must be exactly the children the parent says it sent.

    A child's message is untrusted text: a line in it that looks like another child's header would otherwise supply that
    child's verdict. The parent alone knows whose messages it pasted, so a header that is not in *sent*, or a sent child
    with no header, refuses the input."""
    extra = [c for c in headers if c not in sent]
    if extra:
        raise ReviewError(f"the input has a header for {', '.join(extra)} that --sent does not name: a line inside a message may be "
                          f"imitating a header, so only the children you name with --sent are read")
    missing = [c for c in sent if c not in headers]
    if missing:
        raise ReviewError(f"--sent names {', '.join(missing)} but the input has no header for it")


class Collector:
    """The parent's view of its dispatched reviewers: a verdict, or a failure, by child id, and what to do next."""

    def __init__(self, children: Sequence[str], revision: str) -> None:
        if not children or len(set(children)) != len(children):
            raise ReviewError("a collector needs one or more distinct child ids")
        if not REVISION_RE.fullmatch(revision):
            raise ReviewError(f"revision must be the full 40- or 64-digit lowercase hex revision the brief names, not {revision!r}")
        self._children = list(children)
        self._revision = revision
        #: The one line ``nx codex review-check`` prints for this revision, whole, at the start of a line, no prefix. A bare
        #: marker, one in prose or behind a markdown prefix, or one for another revision is not it. The collector trusts its
        #: children's output: a child that knows the revision can still print this line without running the check (advisory).
        self._checked = re.compile(r"(?m)^" + re.escape(OK) + r" worktree=[^\r\n]+ head=" + revision + r" pins=\d+[ \t]*\r?$")
        self._verdicts: dict[str, str] = {}
        self._failed: dict[str, str] = {}

    @property
    def children(self) -> list[str]:
        return list(self._children)

    @property
    def revision(self) -> str:
        return self._revision

    def is_check_line(self, line: str) -> bool:
        """Whether *line* is the exact check line for this collector's revision."""
        return bool(self._checked.fullmatch(line.rstrip("\r\n")))

    def _known(self, child: str) -> None:
        if child not in self._children:
            raise ReviewError(f"{child} is not a child this parent dispatched ({', '.join(self._children)})")

    def record(self, child: str, verdict: str) -> None:
        self._known(child)
        if self._verdicts.get(child, verdict) != verdict:
            raise ReviewError(f"{child} already returned a different verdict")
        if not _MARK.search(verdict) and not _VERDICT.search(verdict):
            self._failed[child] = "its final message has no `## Verdict` block"
            return
        self._verdicts[child] = verdict
        self._failed.pop(child, None)  # a verdict that arrives after the child was given up on stands

    def fail(self, child: str, reason: str = "closed or errored with no verdict") -> None:
        """The child ended (closed, errored, timed out) and sent no verdict."""
        self._known(child)
        if child in self._verdicts:
            raise ReviewError(f"{child} already returned a verdict")
        self._failed[child] = reason

    def next_step(self) -> tuple[str, list[str] | dict[str, str]]:
        """``("hold", ids)`` on a target mismatch or a verdict whose check never finished, ``("failed", ids)`` for a child that ended
        with no verdict, ``("wait", ids)`` for the children still outstanding, else ``("done", verdicts)``. A hold outranks the
        rest: the target is wrong, or nobody saw it checked. Failing closed is deliberate (RDR-268): a review whose
        ``review-check`` outlasted its yield, or never ran, must not count as a clean pass."""
        blocked = [c for c in self._children if _MARK.search(self._verdicts.get(c, "")) or c in self.unchecked()]
        if blocked:
            return "hold", blocked
        dead = [c for c in self._children if c in self._failed]
        if dead:
            return "failed", dead
        missing = [c for c in self._children if c not in self._verdicts]
        if missing:
            return "wait", missing
        return "done", dict(self._verdicts)

    def unchecked(self) -> list[str]:
        """Children whose verdict carries neither a ``TARGET_MISMATCH`` line nor the exact ``TARGET_OK`` line for this revision:
        the check did not finish, or ran against another target."""
        return [c for c in self._children
                if c in self._verdicts and not _MARK.search(self._verdicts[c]) and not self._checked.search(self._verdicts[c])]

    def dump(self) -> str:
        return json.dumps({"children": self._children, "revision": self._revision, "verdicts": self._verdicts, "failed": self._failed}, indent=1)

    @classmethod
    def load(cls, text: str) -> Collector:
        try:
            data = json.loads(text)
            collector = cls(data["children"], data["revision"])
            collector._verdicts = {str(k): str(v) for k, v in data["verdicts"].items()}
            collector._failed = {str(k): str(v) for k, v in data["failed"].items()}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:  # ReviewError is a ValueError
            raise ReviewError(f"the collector state is not one this command wrote ({exc})") from exc
        return collector
