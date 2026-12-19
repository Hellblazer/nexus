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
   CI run of its own: the ``CI`` workflow's push run concluded ``success`` and its ``pytest-gate`` check-run is ``success``. When any
   of the K commits touches ``service/``, Java is read the way the engine skill reads it (:func:`nexus.ci_service_verdict.java_green_for_tree`):
   Service CI is its own workflow, path-filtered to ``service/**``, so most commits have no run, and a green run on an earlier
   commit with an identical ``service/`` tree counts. A fork with no run of its own, a run still going, or a cancelled run refuses:
   "the cut point <fork12> has no CI run of its own; cut at a commit that has one". Nothing is judged when K is 0.

B. Every other non-merge commit R in ``fork..<release-ref>`` (a pick, a develop commit merged in after the cut, a release-only
   fix), one by one:

1. Its develop twin X. R itself when R is an ancestor of ``<develop>``; else the sha in R's ``(cherry picked from commit <sha>)``
   trailer: a sha this clone lacks exits 2 ("fetch origin develop first"), a commit that is not on develop refuses ("pick from
   <sha>, which is not on develop"), one that is on develop is X; else the develop commit with R's ``git patch-id --stable`` among
   the last :data:`PATCH_ID_WINDOW` develop commits. No trailer and no patch-id match: R is release-only (a fix written on the release
   branch), listed as "release-only, judged by release-PR CI" and not refused.
2. The covering commit D: the first commit on ``X`` then ``git rev-list --topo-order --reverse --ancestry-path X..<develop>`` that has a
   develop CI run with a verdict. By ancestry, never by time, and not through ``ci_service_verdict.covering_commits``, which walks
   BACKWARD over commits sharing a ``service/`` tree and so cannot find descendants. Batched pushes leave intermediate commits with
   no run of their own, so a run on a later descendant covers an earlier pick. A cancelled run judged nothing and is passed over. A
   run still active on an earlier commit is passed over too; it is the answer only if no later commit has a verdict.
3. D's verdict: the ``CI`` push run concluded ``success``; the ``pytest-gate`` check-run on D is ``success`` (read page by page;
   develop carries 31+); and, when X touches ``service/``, Java as in A, for D's ``service/`` tree.
   A red D is superseded, and the pick judged at G instead, when all of these hold (the coordinator's rule for 8.10.4, where two
   RDR-260 guard pushes went red before their fix pushes went green):
   - G is the first commit after D on ``--ancestry-path D..<develop>`` whose run is green (a later red or an active run is passed over);
   - G passes 3 itself (``pytest-gate``, Java when X touches ``service/``) and 4 below, so the pick's change is intact at G;
   - the release carries (as a pick's develop twin, or as an ancestor of the release ref) every non-merge commit on
     ``--ancestry-path D..G``, G included, whatever files it touches: those pushes turned the red run green, and a fix in a file X
     does not touch (the test X's guard broke, an inventory entry) is as much the fix as one in X's own files;
   - and every non-merge commit on ``--ancestry-path X..D`` that touches a path X touches, for the same reason.
   Otherwise the red refuses as before, naming why it was not superseded; the remedy is to pick the named commit, cut at G, or,
   for a commit on D..G that the release owner judges unrelated to the red, ``--not-a-fix <sha> "<reason>"``. The flag takes a
   required reason, counts only for a commit strictly between D and G (never G, never the twin of a commit the release carries),
   and is printed per row, as a ``NOT-A-FIX`` line and in the summary line as the release owner's recorded judgment. A named sha
   that is a pick, or that no supersede ever met as a commit strictly between a red run and its green run, refuses.
   Known limit: ``--ancestry-path`` from X reads only X's descendants and ``--no-merges`` skips merges, so a commit that reached
   develop through a merge (a main back-merge) is not required and does not block. Develop is linear apart from those back-merges.
4. The release must carry nothing CI at D did not test, limited to what X changed. R is the release-ref's tree, P is X^. For each
   path X touches, lines are counted as multisets (stripped, blank lines ignored). Refuse when:
   - the release carries a line X adds that D lacks (``count_R > count_D``, and D holds fewer copies than X's own file does);
   - the release lacks a line X deletes that D has back (``count_R < count_D``, and D holds more copies than X's own file does);
   - a binary path: R's blob differs from D's and equals X's;
   - X's content is in the release at a path D lacks, or a path X deletes is gone from the release and present at D.
   A revert on develop (deletion-only, binary, duplicate-line) refuses. A series of picks where a later one rewrites an earlier
   one's lines passes, because the release does not carry the old line either. The "D holds fewer copies than X's file" clause
   keeps a line other picks also add (a lone ``}``) from refusing a pick whose covering commit is X itself.
   Reason: ``release carries content CI at D did not test: path:line[:80] (N of M)``; a deleted line shows with a leading ``-``.

Exit 0: the cut point and every pick passed, or a commit is release-only (zero commits examined is a legitimate 0 and says so). Exit 1: names every
refused release sha and its reason. Exit 2: ``gh`` or ``git`` could not be read; that is never a pass.

Known limit of 4: lines are counted per file, not placed. A revert of a change made only of lines D still carries as many of as X's file
does (a lone ``}``) passes; so does one on a release base that holds fewer copies of the line than develop. A binary file the pick changes and develop regenerates later refuses (the release carries the pick's bytes, CI tested others): re-pick at the regenerating commit. A pick the release carries in a conflict-resolved form is judged by X's lines, not the release's own.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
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


def _blob(rev: str, path: str, cwd: Path | None) -> bytes | None:
    """The bytes of *path* at *rev*, None when the path is not in that tree."""
    done = _run_git(["show", f"{rev}:{path}"], cwd, None, None)
    return done.stdout if done.returncode == 0 else None


def _line_counts(blob: bytes | None) -> Counter[str]:
    """The lines of a text blob as a multiset: stripped, blank lines ignored."""
    if blob is None:
        return Counter()
    return Counter(t for t in (ln.strip() for ln in blob.decode(errors="replace").splitlines()) if t)


@dataclass
class PathChange:
    """What one commit does to one path: the lines it adds and removes, and whether it deletes or creates the file or changes a binary."""

    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    deleted: bool = False
    created: bool = False
    binary: bool = False


def _patch_changes(patch: str) -> dict[str, PathChange]:
    """The per-path changes of a ``git diff -U0 --no-renames`` text (a rename reads as a delete and a create)."""
    changes: dict[str, PathChange] = {}
    current: PathChange | None = None
    in_hunk = False
    for line in patch.splitlines():
        header = _DIFF_HEADER.match(line)
        if header:
            current, in_hunk = changes.setdefault(header.group(1), PathChange()), False
        elif current is None:
            continue
        elif in_hunk and line.startswith("+"):
            current.added.append(line[1:])
        elif in_hunk and line.startswith("-"):
            current.removed.append(line[1:])
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk and line.startswith("deleted file mode"):
            current.deleted = True
        elif not in_hunk and line.startswith("new file mode"):
            current.created = True
        elif not in_hunk and (line.startswith("Binary files ") or line.startswith("GIT binary patch")):
            current.binary = True
    return changes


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
    release_only: bool = False
    #: a red covering commit that a later green G superseded (step 3); *covering* is then G
    red_at: str | None = None
    #: the ``--not-a-fix`` commits this supersede relied on, as printed
    excused: str = ""

    def line(self) -> str:
        if self.release_only:
            return f"{_short(self.release_sha)}  {RELEASE_ONLY}"
        if self.twin is None:
            return f"{_short(self.release_sha)}  refused: {self.refusal}"
        verdict = f"refused: {self.refusal}" if self.refusal else "ok"
        if self.red_at and not self.refusal:
            carries = f"the release carries every push between except {self.excused}" if self.excused else "the release carries every push between"
            verdict = f"ok (red at {_short(self.red_at)}, superseded by {_short(self.covering)}; {carries})"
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
    release: str
    _ci: dict[str, tuple[str, sv.RunRecord | None]] = field(default_factory=dict)
    _checks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _patch_map: dict[str, str] | None = None
    #: the develop twins of every commit the release carries after the cut point (step 3's supersede rule)
    picked: frozenset[str] = frozenset()
    #: ``--not-a-fix``: full sha -> the release owner's reason; *used* records each one a supersede relied on
    not_a_fix: dict[str, str] = field(default_factory=dict)
    used: set[str] = field(default_factory=set)

    # -- mapping (step 1)
    def twin(self, sha: str) -> tuple[str | None, str | None]:
        """``(X, refusal)``: the develop twin of *sha*, or a refusal for a trailer that names a commit not on develop, or neither (a
        release-only commit). A trailer sha this clone lacks raises :class:`GhUnreadableError`: fetch develop and run again."""
        if _is_ancestor(sha, self.develop, self.cwd):
            return sha, None
        trailers = _TRAILER.findall(_git_text(["show", "-s", "--format=%B", sha], self.cwd))
        if trailers:
            source = trailers[-1]
            if _run_git(["cat-file", "-e", f"{source}^{{commit}}"], self.cwd, None, None).returncode != 0:
                raise GhUnreadableError(f"{_short(sha)} names (cherry picked from commit {_short(source)}), which this clone lacks: fetch origin develop first")
            if _is_ancestor(source, self.develop, self.cwd):
                return source, None
            return None, f"pick from {_short(source)}, which is not on develop"
        return self._by_patch_id(sha), None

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

    def _touched(self, sha: str) -> set[str]:
        return set(_git_text(["-c", "core.quotepath=off", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha], self.cwd).splitlines())

    def supersede(self, x: str, red: str) -> tuple[str | None, str]:
        """``(G, why_not)``: the green commit that supersedes the red covering commit *red* for twin *x* (step 3), or None and why not."""
        later = _git_text(["rev-list", "--topo-order", "--reverse", "--ancestry-path", f"{red}..{self.develop}"], self.cwd).split()
        g = next((c for c in later if self._ci_state(c)[0] == "green"), None)
        if g is None:
            return None, "no later green run"
        reason = _named_verdict(self.check_runs(g), PYTEST_GATE, PYTEST_GATE, f"{PYTEST_GATE} missing")
        if reason is None and self.touches_service(x):
            reason = self.java(g)
        reason = reason or self.untested(x, g)
        if reason:
            return None, f"at {_short(g)}: {reason}"
        def carried(c: str) -> bool:
            return c in self.picked or _is_ancestor(c, self.release, self.cwd)

        fixes = _git_text(["rev-list", "--no-merges", "--topo-order", "--reverse", "--ancestry-path", f"{red}..{g}"], self.cwd).split()
        excused: list[str] = []
        for c in fixes:
            if not carried(c) and c != g and c in self.not_a_fix:
                excused.append(c)
                continue
            if not carried(c):
                return None, f"{_short(c)} landed between the red run on {_short(red)} and the green run on {_short(g)} and the release does not carry it"
        paths = self._touched(x)
        before = _git_text(["rev-list", "--no-merges", "--topo-order", "--reverse", "--ancestry-path", f"{x}..{red}"], self.cwd).split()
        for c in before:
            shared = sorted(paths & self._touched(c))
            if shared and not carried(c):
                return None, f"{_short(c)} changes {shared[0]} before the red run on {_short(red)} and the release does not carry it"
        self.used.update(excused)
        return g, "; ".join(f"not-a-fix {_short(c)}" for c in excused)

    # -- the release carries nothing CI at D did not test (step 4)
    def untested(self, x: str, d: str) -> str | None:
        """None when the release carries nothing CI at D did not test of what X changed, else why not (see the module docstring)."""
        patch = _git_text(["-c", "core.quotepath=off", "diff-tree", "-p", "-U0", "--no-renames", "--root", "--no-commit-id", x], self.cwd)
        first: str | None = None
        bad = items = 0

        def lost(where: str) -> None:
            nonlocal first, bad
            first = first or where
            bad += 1

        for path, change in _patch_changes(patch).items():
            items += 1
            rel, ci, twin = (_blob(rev, path, self.cwd) for rev in (self.release, d, x))
            if change.deleted:
                if rel is None and ci is not None:
                    lost(f"{path}:(deleted by the pick, back at D)")
                continue
            if ci is None and rel is not None and rel == twin:
                lost(f"{path}:(absent at D, in the release)")
                continue
            if change.binary:
                if rel != ci and rel == twin:
                    lost(f"{path}:(binary: the release carries the pick's version, D has another)")
                continue
            c_rel, c_ci, c_twin = _line_counts(rel), _line_counts(ci), _line_counts(twin)
            for text in dict.fromkeys(t for t in (ln.strip() for ln in change.added) if t):
                items += 1
                if c_rel[text] > c_ci[text] and c_ci[text] < c_twin[text]:
                    lost(f"{path}:{text[:CLIP]}")
            for text in dict.fromkeys(t for t in (ln.strip() for ln in change.removed) if t):
                items += 1
                if c_rel[text] < c_ci[text] and c_ci[text] > c_twin[text]:
                    lost(f"{path}:-{text[:CLIP]}")
        if first is None:
            return None
        return f"release carries content CI at {_short(d)} did not test: {first} ({bad} of {items})"

    # -- the verdict on D (step 3)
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

    def _service_runs(self, sha: str) -> list[sv.RunRecord]:
        got = self.gh_json(f"repos/{self.repo}/actions/workflows/{sv.WORKFLOW_FILE}/runs?per_page={sv.RUNS_READ}&head_sha={sha}")
        if not isinstance(got, dict) or not isinstance(got.get("workflow_runs"), list):
            raise GhUnreadableError(f"Service CI runs of {_short(sha)}: unexpected shape")
        return sv.parse_runs(got["workflow_runs"])

    def _java_job(self, run_id: int) -> str | None:
        got = self.gh_json(f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100&filter=latest")
        if not isinstance(got, dict) or not isinstance(got.get("jobs"), list):
            raise GhUnreadableError(f"jobs of Service CI run {run_id}: unexpected shape")
        found = [j.get("conclusion") for j in got["jobs"] if isinstance(j, dict) and j.get("name") == JAVA_JOB]
        return found[0] if found and isinstance(found[0], str) else None

    def java(self, sha: str) -> str | None:
        """A refusal reason for Java at *sha*, or None when green. Read as the engine skill reads it: a green Service CI run on an
        earlier commit with an identical ``service/`` tree counts, because Service CI runs only on pushes that touch ``service/``."""
        v = sv.java_green_for_tree(self.repo, sha, cwd=self.cwd, runs_for=self._service_runs, java=self._java_job)
        if v.status == sv.GREEN:
            return None
        if v.status == sv.UNREADABLE:
            raise GhUnreadableError(v.detail)
        if v.status == sv.PENDING:
            return f"Java still running ({v.detail})"
        if v.status == sv.RED:
            return f"Java red (Service CI run {v.run_id} on {_short(v.covering_sha)} with the same service/ tree)"
        return f"Java job missing ({v.detail})"

    def touches_service(self, x: str) -> bool:
        names = _git_text(["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", x], self.cwd).splitlines()
        return any(n.startswith("service/") for n in names)

    def service_in_range(self, base: str, fork: str) -> bool:
        names = _git_text(["log", "--no-merges", "--name-only", "--format=", f"{base}..{fork}"], self.cwd).splitlines()
        return any(n.startswith("service/") for n in names)

    def judge_cut(self, base: str, fork: str, covered: int) -> Cut:
        """The one verdict on the cut point: fork's own develop CI run, its ``pytest-gate`` and, with ``service/`` behind it, Java."""
        name = _short(fork)
        state, run = self._ci_state(fork)
        if state == "none":
            return Cut(fork, covered, f"the cut point {name} has no CI run of its own; cut at a commit that has one")
        if state == "active":
            return Cut(fork, covered, f"the cut point {name} has a CI run in progress")
        if state == "red":
            return Cut(fork, covered, f"the cut point {name} is red (CI run concluded {run.conclusion if run else '?'})")
        reason = _named_verdict(self.check_runs(fork), PYTEST_GATE, PYTEST_GATE, f"{PYTEST_GATE} missing")
        if reason is None and self.service_in_range(base, fork):
            reason = self.java(fork)
        return Cut(fork, covered, f"the cut point {name}: {reason}" if reason else None)

    def examine(self, release_sha: str) -> Row:
        x, refusal = self.twin(release_sha)
        if refusal:
            return Row(release_sha, refusal=refusal)
        if x is None:
            return Row(release_sha, release_only=True)
        d, state, run, pending = self.covering(x)
        if d is None:
            return Row(release_sha, x, None, f"in progress (run on {_short(pending)})" if pending else "no covering run yet")
        if state == "red":
            g, why_not = self.supersede(x, d)
            if g is None:
                return Row(release_sha, x, d, f"red (CI run concluded {run.conclusion if run else '?'} on {_short(d)}); not superseded: {why_not}")
            return Row(release_sha, x, g, red_at=d, excused=why_not)
        reason = _named_verdict(self.check_runs(d), PYTEST_GATE, PYTEST_GATE, f"{PYTEST_GATE} missing")
        if reason is None and self.touches_service(x):
            reason = self.java(d)
        return Row(release_sha, x, d, reason or self.untested(x, d))


def examine_all(
    release_ref: str, base: str, develop: str, repo: str, gh_json: GhJson, cwd: Path | None, not_a_fix: Sequence[Sequence[str]] = (),
) -> tuple[Cut | None, list[Row], list[str]]:
    """The cut verdict, one row per pick, and the ``--not-a-fix`` lines (``NOT-A-FIX`` judgments and ``REFUSED`` misuses)."""
    release_sha, base_sha, develop_sha = (_resolve(r, cwd) for r in (release_ref, base, develop))
    fork = _git_text(["merge-base", release_sha, develop_sha], cwd).strip()
    behind = _git_text(["rev-list", "--no-merges", f"{base_sha}..{fork}"], cwd).split()
    picks = _git_text(["rev-list", "--no-merges", "--reverse", release_sha, f"^{base_sha}", f"^{fork}"], cwd).split()
    checker = Checker(gh_json, repo, cwd, develop_sha, release_sha)
    cut = checker.judge_cut(base_sha, fork, len(behind)) if behind else None
    checker.picked = frozenset(t for t in (checker.twin(c)[0] for c in picks) if t)
    named: dict[str, tuple[str, str]] = {}
    for given, reason in not_a_fix:
        full = _git_text(["rev-parse", "--verify", "--quiet", f"{given}^{{commit}}"], cwd).strip()
        named[full] = (given, reason.strip())
    checker.not_a_fix = {full: reason for full, (_, reason) in named.items() if reason and full not in checker.picked and full not in picks}
    rows = [checker.examine(c) for c in picks]
    notes: list[str] = []
    for full, (given, reason) in named.items():
        if not reason:
            notes.append(f"REFUSED --not-a-fix {_short(full)}: a reason is required")
        elif full in checker.picked or full in picks:
            notes.append(f"REFUSED --not-a-fix {_short(full)}: the release carries it as a pick; a pick is never excused")
        elif full not in checker.used:
            notes.append(f"REFUSED --not-a-fix {_short(full)}: no supersede met it strictly between a red run and its green run")
        else:
            notes.append(f"NOT-A-FIX {_short(full)}: {reason} (the release owner's recorded judgment)")
    return cut, rows, notes


def report(cut: Cut | None, rows: list[Row], release_ref: str, base: str, notes: Sequence[str] = ()) -> int:
    if cut:
        _out(cut.line())
    for row in rows:
        _out(row.line())
    covered = cut.covered if cut else 0
    mapped = sum(1 for r in rows if not r.release_only)
    judged = [n for n in notes if n.startswith("NOT-A-FIX ")]
    tail = f"; {len(judged)} not-a-fix judged by the release owner: " + ", ".join(n.split()[1].rstrip(":") for n in judged) if judged else ""
    _out(f"{covered + len(rows)} commits examined ({covered} at the cut point, {mapped} picks from develop, {len(rows) - mapped} release-only){tail}")
    for note in judged:
        _out(note)
    if not covered and not rows:
        _out(f"nothing to check: {release_ref} adds no non-merge commit over {base}")
    refused = [(_short(cut.fork), cut.refusal)] if cut and cut.refusal else []
    refused += [(_short(r.release_sha), r.refusal) for r in rows if r.refusal]
    for sha, why in refused:
        _out(f"REFUSED {sha}: {why}")
    misuse = [n for n in notes if n.startswith("REFUSED ")]
    for note in misuse:
        _out(note)
    return 1 if refused or misuse else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Refuse a release-branch commit whose develop twin has no green covering develop CI run.")
    p.add_argument("--release-ref", default="HEAD")
    p.add_argument("--base", default="origin/main")
    p.add_argument("--develop", default="origin/develop")
    p.add_argument("--repo", default=DEFAULT_REPO)
    p.add_argument(
        "--not-a-fix", nargs=2, action="append", default=[], metavar=("SHA", "REASON"),
        help="a develop commit between a red run and its green run that the release owner judges unrelated to the red (reason required)",
    )
    return p


def main(argv: Sequence[str] | None = None, *, gh_json: GhJson | None = None, cwd: Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cut, rows, notes = examine_all(args.release_ref, args.base, args.develop, args.repo, gh_json or _default_gh_json, cwd, args.not_a_fix)
    except GhUnreadableError as exc:
        _err(f"UNREADABLE: {exc}")
        return 2
    return report(cut, rows, args.release_ref, args.base, notes)


if __name__ == "__main__":
    sys.exit(main())
