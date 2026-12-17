#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; .claude/skills/release/SKILL.md
# class: A
"""Refuse a release-branch push that carries a commit develop CI has not judged green (nexus-zzbtl).

On release 8.10.2 commits were cherry-picked into the release branch before develop CI had run on them. Release-PR CI went red and
the preflight and battery reran: 0.7 to 1.2 h lost (Sam's directive, T2 ``nexus/sam-directive-release-time-low-hanging-fruit-2026-12-16``).
This is a gate and it refuses (exit 1); it is not a report-mode accounting check (the coordinator's ruling on the bead).

    check_release_picks_green.py [--release-ref HEAD] [--base origin/main] [--develop origin/develop] [--repo Hellblazer/nexus]

A release branch is cut from develop (Step 7), so most of ``<base>..<release-ref>`` is develop history that CI tested together, as the
cut tree, not commit by commit. The gate therefore judges two things:

A. The cut point, once. ``fork = git merge-base <release-ref> <develop>``. The ``K`` non-merge commits of ``<base>..fork`` are
   covered by one verdict on fork, listed as one line ("K commits covered by the cut point <fork12> (green)"). fork needs a develop
   CI run of its own: the ``CI`` workflow's push run concluded ``success``, the ``pytest-gate`` check-run is ``success``, and, when any
   of the K commits touches ``service/``, the Java job is ``success``. A fork with no run of its own, a run still going, or a cancelled
   run refuses: "the cut point <fork12> has no CI run of its own; cut at a commit that has one". (The alternative, a later descendant
   whose diff from fork touches no path the release takes from fork, was not built: it is subtle to state and to test, and the
   remedy for the refusal is one command, cutting at a commit that has a run.) Nothing is judged when K is 0.

B. Every other non-merge commit R in ``fork..<release-ref>`` (a pick, a commit merged in from develop after the cut, a release-only
   fix), one by one:

1. Its develop twin X. R itself when R is an ancestor of ``<develop>``; else the sha in R's ``(cherry picked from commit <sha>)``
   trailer when that sha is an ancestor of develop; else the develop commit with R's ``git patch-id --stable`` among the last
   :data:`PATCH_ID_WINDOW` develop commits. No twin: R is release-only (a fix written on the release branch), listed as
   "release-only, judged by release-PR CI" and not refused.
2. The covering commit D: the first commit on ``X`` then ``git rev-list --topo-order --reverse --ancestry-path X..<develop>`` that has a
   develop CI run with a verdict. By ancestry, never by time, and not through ``ci_service_verdict.covering_commits``, which walks
   BACKWARD over commits sharing a ``service/`` tree and so cannot find descendants. Batched pushes leave intermediate commits with
   no run of their own, so a run on a later descendant covers an earlier pick. A cancelled run judged nothing and is passed over. A
   run still active on an earlier commit is passed over too; it is the answer only if no later commit has a verdict.
3. X's change must still be in D's tree. First try: the reverse of X's patch applies to D's tree (``git apply --reverse --check
   --cached`` against a temporary index; the repository is not touched). When it does not apply, which an edit beside X's hunk also
   causes, the fallback is presence: every line X adds is still in D's blob of the same file (stripped, blank lines ignored, counted
   with multiplicity), a file X deletes is still absent, a binary file X changes is still there. A revert or rewrite removes X's
   lines and fails it: "change not intact at covering commit D (first missing: file:text; N of M changes missing; git apply: <first stderr line>)", the
   line cut to :data:`CLIP` characters.
4. D's verdict: the ``CI`` workflow's develop push run concluded ``success``; the ``pytest-gate`` check-run on D is ``success``;
   and, when X touches ``service/``, the ``Java tests + jOOQ codegen drift guard`` check-run on D is ``success``. Check-runs are
   read page by page (develop carries 31+; the first page alone has missed one).

Exit 0: the cut point and every pick passed, or a commit is release-only (zero commits examined is a legitimate 0 and says so). Exit 1: names every
refused release sha and its reason. Exit 2: ``gh`` or ``git`` could not be read; that is never a pass.

Known limit of step 3: presence is a count of lines, not of places. A revert of a change made only of lines D still carries elsewhere
in the file (a lone ``}``) passes the fallback; the reverse apply is the exact test and the fallback is the tolerance.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from nexus import ci_service_verdict as sv
from nexus.bounded_subprocess import run_bounded

GhUnreadableError = sv.GhUnreadableError

DEFAULT_REPO = sv.DEFAULT_REPO
CI_WORKFLOW_FILE = "ci.yml"
PYTEST_GATE = "pytest-gate"
JAVA_JOB = sv.JAVA_JOB
#: develop commits whose patch-ids a trailer-less pick is matched against
PATCH_ID_WINDOW = 500
CHECK_RUNS_PER_PAGE = 100
MAX_CHECK_RUN_PAGES = 30
SHORT = 12
#: characters of a missing line a refusal quotes
CLIP = 80
RELEASE_ONLY = "release-only, judged by release-PR CI"
_DIFF_HEADER = re.compile(r"^diff --git a/(.+) b/\1$")
_TRAILER = re.compile(r"\(cherry picked from commit ([0-9a-f]{40})\)")
_GIT_TIMEOUT_S = 120
_FLOOR = datetime.min.replace(tzinfo=timezone.utc)

GhJson = Callable[[str], Any]


def _short(sha: str | None) -> str:
    return sha[:SHORT] if sha else "-"


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")


def _err(text: str) -> None:
    sys.stderr.write(text + "\n")


# ---- git --------------------------------------------------------------------------------------------------------------------

def _run_git(args: Sequence[str], cwd: Path | None, input: bytes | None, env: dict[str, str] | None) -> subprocess.CompletedProcess[bytes]:  # noqa: A002
    try:
        return run_bounded(
            ["git", *args], timeout=_GIT_TIMEOUT_S, cwd=cwd, env=env, input=input, text=False, encoding=None, errors=None, check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:  # a timeout or a missing binary is "could not read", never a pass
        raise GhUnreadableError(f"git {args[0]}: {exc}") from exc


def _git(args: Sequence[str], cwd: Path | None, *, input: bytes | None = None, env: dict[str, str] | None = None) -> bytes:  # noqa: A002
    """git's stdout as bytes; raises :class:`GhUnreadableError` for a non-zero exit."""
    done = _run_git(args, cwd, input, env)
    if done.returncode != 0:
        raise GhUnreadableError(f"git {' '.join(args[:3])}: exit {done.returncode}: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


def _git_text(args: Sequence[str], cwd: Path | None) -> str:
    return _git(args, cwd).decode(errors="replace")


def _resolve(ref: str, cwd: Path | None) -> str:
    return _git_text(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd).strip()


def _is_ancestor(candidate: str, descendant: str, cwd: Path | None) -> bool:
    """``git merge-base --is-ancestor``: 0 yes, 1 no; a sha the clone lacks (128) is a no, never a failure."""
    return _run_git(["merge-base", "--is-ancestor", candidate, descendant], cwd, None, None).returncode == 0


def _blob_id(commit: str, path: str, cwd: Path | None) -> str:
    done = _run_git(["rev-parse", "--verify", "--quiet", f"{commit}:{path}"], cwd, None, None)
    return done.stdout.decode().strip() if done.returncode == 0 else ""


def _added_lines(patch: str) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """``(added, deleted, binary)`` of a ``git diff -U0 --no-renames`` text: the lines each file gains, the files removed, the binary files."""
    added: dict[str, list[str]] = {}
    deleted: list[str] = []
    binary: list[str] = []
    path: str | None = None
    in_hunk = False
    for line in patch.splitlines():
        header = _DIFF_HEADER.match(line)
        if header:
            path, in_hunk = header.group(1), False
        elif path is None:
            continue
        elif in_hunk and line.startswith("+"):
            added.setdefault(path, []).append(line[1:])
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk and line.startswith("deleted file mode"):
            deleted.append(path)
        elif not in_hunk and (line.startswith("Binary files ") or line.startswith("GIT binary patch")):
            binary.append(path)
    return added, [p for p in deleted if p not in added], binary


def _patch_ids(log_bytes: bytes, cwd: Path | None) -> list[tuple[str, str]]:
    """``(patch-id, commit)`` pairs from ``git patch-id --stable`` over *log_bytes* (``git log -p`` output), in input order."""
    text = _git(["patch-id", "--stable"], cwd, input=log_bytes).decode(errors="replace")
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 2:
            pairs.append((fields[0], fields[1]))
    return pairs


# ---- gh ---------------------------------------------------------------------------------------------------------------------

def _default_gh_json(path: str) -> Any:
    return sv._gh_json(path, ".")  # noqa: SLF001 -- the one gh reader the verdict module owns; ``--jq .`` is the whole body


def _newest_first(runs: list[sv.RunRecord]) -> list[sv.RunRecord]:
    return sorted(runs, key=lambda r: (r.created_at or _FLOOR, r.run_id), reverse=True)


def _named_verdict(checks: list[dict[str, Any]], name: str, label: str, missing: str) -> str | None:
    """A refusal reason for the check-run(s) called *name*, or None when every one concluded ``success``."""
    found = [c for c in checks if c.get("name") == name]
    if not found:
        return missing
    for c in found:
        if c.get("status") != "completed":
            return f"{label} not finished"
        conclusion = c.get("conclusion")
        if conclusion == "success":
            continue
        red = sv.verdict(conclusion if isinstance(conclusion, str) else None) == "red"
        return f"{label} red ({conclusion})" if red else f"{label} not green ({conclusion})"
    return None


# ---- the examination --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Row:
    release_sha: str
    twin: str | None = None
    covering: str | None = None
    refusal: str | None = None

    @property
    def release_only(self) -> bool:
        return self.twin is None

    def line(self) -> str:
        if self.release_only:
            return f"{_short(self.release_sha)}  {RELEASE_ONLY}"
        verdict = f"refused: {self.refusal}" if self.refusal else "ok"
        return f"{_short(self.release_sha)}  twin={_short(self.twin)}  covering={_short(self.covering)}  {verdict}"


@dataclass(frozen=True)
class Cut:
    """The cut point: *covered* develop commits behind *fork* judged together; *refusal* None means green."""

    fork: str
    covered: int
    refusal: str | None = None

    def line(self) -> str:
        return f"{self.covered} commits covered by the cut point {_short(self.fork)} ({'green' if not self.refusal else 'refused: ' + self.refusal})"


@dataclass
class Checker:
    gh_json: GhJson
    repo: str
    cwd: Path | None
    develop: str
    _ci: dict[str, tuple[str, sv.RunRecord | None]] = field(default_factory=dict)
    _checks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _indexes: dict[str, str] = field(default_factory=dict)
    _patch_map: dict[str, str] | None = None
    _tmp: tempfile.TemporaryDirectory[str] | None = None

    # -- mapping (step 1)
    def twin(self, sha: str) -> str | None:
        if _is_ancestor(sha, self.develop, self.cwd):
            return sha
        trailers = _TRAILER.findall(_git_text(["show", "-s", "--format=%B", sha], self.cwd))
        if trailers and _is_ancestor(trailers[-1], self.develop, self.cwd):
            return trailers[-1]
        return self._by_patch_id(sha)

    def _by_patch_id(self, sha: str) -> str | None:
        if self._patch_map is None:
            log = _git(["log", "-p", "--no-merges", "-n", str(PATCH_ID_WINDOW), self.develop], self.cwd)
            self._patch_map = {}
            for pid, commit in _patch_ids(log, self.cwd):
                self._patch_map.setdefault(pid, commit)  # newest first: the live application of a patch applied, reverted, reapplied
        mine = _patch_ids(_git(["log", "-p", "--no-merges", "-n", "1", sha], self.cwd), self.cwd)
        return self._patch_map.get(mine[0][0]) if mine else None

    # -- the walk (step 2)
    def _ci_state(self, sha: str) -> tuple[str, sv.RunRecord | None]:
        """``green``, ``red``, ``active`` or ``none`` for develop's CI push runs on *sha*: the newest run with a verdict or still going."""
        if sha not in self._ci:
            got = self.gh_json(
                f"repos/{self.repo}/actions/workflows/{CI_WORKFLOW_FILE}/runs?branch=develop&event=push&head_sha={sha}&per_page=100",
            )
            if not isinstance(got, dict) or not isinstance(got.get("workflow_runs"), list):
                raise GhUnreadableError(f"CI runs of {_short(sha)}: unexpected shape")
            state: tuple[str, sv.RunRecord | None] = ("none", None)
            for run in _newest_first([r for r in sv.parse_runs(got["workflow_runs"]) if r.head_sha == sha]):
                if run.status != "completed":
                    state = ("active", run)
                    break
                v = sv.verdict(run.conclusion)
                if v is not None:  # a cancelled or skipped run judged nothing: the next newest speaks
                    state = (v, run)
                    break
            self._ci[sha] = state
        return self._ci[sha]

    def covering(self, x: str) -> tuple[str | None, str, sv.RunRecord | None, str | None]:
        """``(D, state, run, pending)``: the first commit from *x* down its develop descendants with a green or red run (D None when
        none has one), and *pending*, the first commit whose run is still active."""
        descendants = _git_text(["rev-list", "--topo-order", "--reverse", "--ancestry-path", f"{x}..{self.develop}"], self.cwd).split()
        pending: str | None = None
        for d in [x, *descendants]:
            state, run = self._ci_state(d)
            if state == "active":
                pending = pending or d
            elif state in ("green", "red"):
                return d, state, run, pending
        return None, "none", None, pending

    # -- the change is still there (step 3)
    def _index(self, d: str) -> str:
        if d not in self._indexes:
            if self._tmp is None:
                self._tmp = tempfile.TemporaryDirectory(prefix="release-picks-")
            path = os.path.join(self._tmp.name, f"index-{len(self._indexes)}")
            _git(["read-tree", d], self.cwd, env={**os.environ, "GIT_INDEX_FILE": path})
            self._indexes[d] = path
        return self._indexes[d]

    def intact(self, x: str, d: str) -> str | None:
        """None when X's change is still in D's tree, else why not (the first missing line and git's own complaint).

        First try: the reverse of X's patch applies to D (a throw-away index; nothing in the repository moves). When it does not,
        which a neighbouring edit also causes, fall back to presence: every line X adds is still in D's blob of the same file
        (stripped, blank lines ignored, counted with multiplicity), and a file X deletes is still absent."""
        if x == d:
            return None
        patch = _git(["diff-tree", "-p", "--binary", "--root", "--no-commit-id", x], self.cwd)
        if not patch.strip():
            return None
        env = {**os.environ, "GIT_INDEX_FILE": self._index(d)}
        done = _run_git(["apply", "--reverse", "--check", "--cached", "--whitespace=nowarn"], self.cwd, patch, env)
        if done.returncode == 0:
            return None
        lines = done.stderr.decode(errors="replace").strip().splitlines()
        complaint = lines[0] if lines else ""
        first, missing, total = self._missing(x, d)
        if first is None:
            return None
        return f"first missing: {first}; {missing} of {total} changes missing" + (f"; git apply: {complaint}" if complaint else "")

    def _missing(self, x: str, d: str) -> tuple[str | None, int, int]:
        """``(first, missing, total)`` over X's changes: the lines it adds (counted with multiplicity), the files it deletes and the
        binary files it changes. *first* is ``path:text`` of the first missing one (cut to :data:`CLIP` characters), None when all
        are still at D. A binary file is judged by presence only: it cannot be compared line by line, and a generated one is
        rewritten by later commits."""
        added, deleted, binary = _added_lines(_git_text(["-c", "core.quotepath=off", "diff-tree", "-p", "-U0", "--no-renames", "--root", "--no-commit-id", x], self.cwd))
        first: str | None = None
        missing = total = 0

        def lost(where: str, n: int = 1) -> None:
            nonlocal first, missing
            first = first or where
            missing += n

        for path in deleted:
            total += 1
            if _run_git(["cat-file", "-e", f"{d}:{path}"], self.cwd, None, None).returncode == 0:
                lost(f"{path}:(deleted by the pick, present again)")
        for path in binary:
            total += 1
            if not _blob_id(d, path, self.cwd):
                lost(f"{path}:(binary file gone)")
        for path, lines in added.items():
            stripped = [t for t in (ln.strip() for ln in lines) if t]
            wanted = Counter(stripped)
            blob = _run_git(["show", f"{d}:{path}"], self.cwd, None, None)
            have = Counter(t for t in (ln.strip() for ln in blob.stdout.decode(errors="replace").splitlines()) if t) if blob.returncode == 0 else Counter()
            total += len(stripped)
            for text in dict.fromkeys(stripped):  # first-seen order
                short = wanted[text] - have[text]
                if short > 0:
                    lost(f"{path}:{text[:CLIP]}", short)
        return first, missing, total

    # -- the verdict on D (step 4)
    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        if sha in self._checks:
            return self._checks[sha]
        out: list[dict[str, Any]] = []
        total: Any = None
        for page in range(1, MAX_CHECK_RUN_PAGES + 1):
            got = self.gh_json(f"repos/{self.repo}/commits/{sha}/check-runs?per_page={CHECK_RUNS_PER_PAGE}&filter=latest&page={page}")
            if not isinstance(got, dict) or not isinstance(got.get("check_runs"), list):
                raise GhUnreadableError(f"check-runs of {_short(sha)}: unexpected shape")
            out.extend(c for c in got["check_runs"] if isinstance(c, dict))
            total = got.get("total_count")
            if len(got["check_runs"]) < CHECK_RUNS_PER_PAGE or (isinstance(total, int) and len(out) >= total):
                break
        else:
            raise GhUnreadableError(f"check-runs of {_short(sha)}: more than {MAX_CHECK_RUN_PAGES} pages")
        if isinstance(total, int) and len(out) < total:
            raise GhUnreadableError(f"check-runs of {_short(sha)}: read {len(out)} of {total}")
        self._checks[sha] = out
        return out

    def touches_service(self, x: str) -> bool:
        names = _git_text(["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", x], self.cwd).splitlines()
        return any(n.startswith("service/") for n in names)

    def service_in_range(self, base: str, fork: str) -> bool:
        names = _git_text(["log", "--no-merges", "--name-only", "--format=", f"{base}..{fork}"], self.cwd).splitlines()
        return any(n.startswith("service/") for n in names)

    def judge_cut(self, base: str, fork: str, covered: int) -> Cut:
        """The one verdict on the cut point: fork's own develop CI run, its ``pytest-gate`` and, with ``service/`` behind it, the Java job."""
        name = _short(fork)
        state, run = self._ci_state(fork)
        if state == "none":
            return Cut(fork, covered, f"the cut point {name} has no CI run of its own; cut at a commit that has one")
        if state == "active":
            return Cut(fork, covered, f"the cut point {name} has a CI run in progress")
        if state == "red":
            return Cut(fork, covered, f"the cut point {name} is red (CI run concluded {run.conclusion if run else '?'})")
        checks = self.check_runs(fork)
        reason = _named_verdict(checks, PYTEST_GATE, PYTEST_GATE, f"{PYTEST_GATE} missing")
        if reason is None and self.service_in_range(base, fork):
            reason = _named_verdict(checks, JAVA_JOB, "Java", "Java job missing")
        return Cut(fork, covered, f"the cut point {name}: {reason}" if reason else None)

    def examine(self, release_sha: str) -> Row:
        x = self.twin(release_sha)
        if x is None:
            return Row(release_sha)
        d, state, run, pending = self.covering(x)
        if d is None:
            return Row(release_sha, x, None, f"in progress (run on {_short(pending)})" if pending else "no covering run yet")
        gone = self.intact(x, d)
        if gone:
            return Row(release_sha, x, d, f"change not intact at covering commit {_short(d)} ({gone})")
        if state == "red":
            return Row(release_sha, x, d, f"red (CI run concluded {run.conclusion if run else '?'} on {_short(d)})")
        checks = self.check_runs(d)
        reason = _named_verdict(checks, PYTEST_GATE, PYTEST_GATE, f"{PYTEST_GATE} missing")
        if reason is None and self.touches_service(x):
            reason = _named_verdict(checks, JAVA_JOB, "Java", "Java job missing")
        return Row(release_sha, x, d, reason)

    def close(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()


def examine_all(release_ref: str, base: str, develop: str, repo: str, gh_json: GhJson, cwd: Path | None) -> tuple[Cut | None, list[Row]]:
    release_sha, base_sha, develop_sha = (_resolve(r, cwd) for r in (release_ref, base, develop))
    fork = _git_text(["merge-base", release_sha, develop_sha], cwd).strip()
    behind = _git_text(["rev-list", "--no-merges", f"{base_sha}..{fork}"], cwd).split()
    picks = _git_text(["rev-list", "--no-merges", "--reverse", release_sha, f"^{base_sha}", f"^{fork}"], cwd).split()
    checker = Checker(gh_json, repo, cwd, develop_sha)
    try:
        cut = checker.judge_cut(base_sha, fork, len(behind)) if behind else None
        return cut, [checker.examine(c) for c in picks]
    finally:
        checker.close()


def report(cut: Cut | None, rows: list[Row], release_ref: str, base: str) -> int:
    if cut:
        _out(cut.line())
    for row in rows:
        _out(row.line())
    covered = cut.covered if cut else 0
    mapped = sum(1 for r in rows if not r.release_only)
    _out(f"{covered + len(rows)} commits examined ({covered} at the cut point, {mapped} picks from develop, {len(rows) - mapped} release-only)")
    if not covered and not rows:
        _out(f"nothing to check: {release_ref} adds no non-merge commit over {base}")
    refused = [(_short(cut.fork), cut.refusal)] if cut and cut.refusal else []
    refused += [(_short(r.release_sha), r.refusal) for r in rows if r.refusal]
    for sha, why in refused:
        _out(f"REFUSED {sha}: {why}")
    return 1 if refused else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Refuse a release-branch commit whose develop twin has no green covering develop CI run.")
    p.add_argument("--release-ref", default="HEAD")
    p.add_argument("--base", default="origin/main")
    p.add_argument("--develop", default="origin/develop")
    p.add_argument("--repo", default=DEFAULT_REPO)
    return p


def main(argv: Sequence[str] | None = None, *, gh_json: GhJson | None = None, cwd: Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cut, rows = examine_all(args.release_ref, args.base, args.develop, args.repo, gh_json or _default_gh_json, cwd)
    except GhUnreadableError as exc:
        _err(f"UNREADABLE: {exc}")
        return 2
    return report(cut, rows, args.release_ref, args.base)


if __name__ == "__main__":
    sys.exit(main())
