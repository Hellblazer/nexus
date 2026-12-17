# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.16; scripts/push_check_gate.py
# class: A
"""When the push gate may take a docs-readers proof of ANOTHER tree for the tip's (Sam, 2026-12-16: "yes" to the rebase carry).

``scripts/push_check_gate.py`` calls :func:`carry_problem` only for a proof that already satisfies every other proof check for
its OWN tree (clean, passed, the whole command, the counts, the floor) and whose tree is not the tip's. A proof counts here
when ALL of this holds:

1. it carries ``head`` (the commit ``scripts/watched_pytest.py`` ran on), a full lowercase sha, this repository has that commit,
   and the proof's ``tree`` is that commit's tree;
2. the proof's base (merge-base of ``head`` and the push's base) is an ancestor of the tip's base (merge-base of the tip and the
   push's base); when the two are the same commit, the head's tree must be the tip's tree;
3. the commits from each base to its end are non-empty, hold no merge, and have the same ``git patch-id --verbatim`` sequence
   (whitespace counted; ``--binary`` diffs) and the same per-commit paths, modes and statuses: the same own patches, in the same order.
   The ``--binary`` diffs and the paths, modes and statuses are guards for gits other than the one measured (2.53), where ``patch-id``
   already separates mode-only and binary changes; an own commit with no diff has no patch id, so only the shapes see one that is on
   one side only.

So only the upstream moved under the same own work. It does not show that the docs readers pass over the new upstream commits,
whichever commits they are (code included: the readers read src, tests and service). A clash then shows up as a develop CI red:
in the shard matrix on a code push, in ``test-docs-readers`` on a docs-only push. That is the trade Sam took
(T2 nexus/sam-ruling-docs-proof-rebase-carry-2026-12-16).

What still forces a new proof: a changed own patch (whitespace included), an extra, missing or reordered own commit, a merge among
the own commits, an upstream edit within a hunk's context lines (the patch id hashes context), a new docs-reader test file upstream
(the proof must name every file the tip's selector picks) and a proof made before the ``head`` stamp.

Imported by ``push_check_gate.judge_proof`` inside a guarded import: a fault loading this module leaves the exact-tree rule.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_COMMIT_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SCRUBBED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")


def _run(repo: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args], input=stdin, capture_output=True,
                          env=env, check=False)


def _out(repo: Path, *args: str) -> str | None:
    """git's stdout, stripped, or None when git failed."""
    done = _run(repo, *args)
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else None


def _own_patch_ids(repo: Path, rng: str) -> list[str] | str:
    """The ``git patch-id --verbatim`` of each commit in *rng*, oldest first, or why they cannot be read (a merge among them, a git
    that cannot compute them). ``--verbatim`` keeps whitespace. ``--binary`` puts a binary file's bytes into the diff: on git 2.53 a binary change
    already differs through the hashed ``index`` line, so this is a guard for a git that does not hash it."""
    merges = _out(repo, "rev-list", "--merges", rng)
    if merges is None:
        return f"git could not list {rng}"
    if merges:
        return f"{rng} holds a merge commit, and a patch sequence is only compared over plain commits"
    log = _run(repo, "log", "-p", "--binary", "--reverse", "--no-color", "--no-ext-diff", "--no-textconv", rng)
    ids = _run(repo, "patch-id", "--verbatim", stdin=log.stdout) if log.returncode == 0 else log
    if ids.returncode != 0:
        return f"git could not compute the patch ids of {rng} (git patch-id --verbatim needs git 2.38 or newer)"
    return [ln.split()[0] for ln in ids.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]


def _own_shapes(repo: Path, rng: str) -> list[str] | None:
    """For each commit in *rng*, oldest first, the paths it touches with their modes and statuses (no blob ids). A guard, kept for
    other git versions: on git 2.53 ``patch-id --verbatim`` already tells mode-only changes apart. What it cannot see on any version
    is an own commit with no diff (an empty commit has no patch id), which this list holds as an empty entry."""
    log = _out(repo, "log", "--reverse", "--no-renames", "--no-abbrev", "-r", "--raw", "--format=tformat:@", rng)
    if log is None:
        return None
    shapes: list[str] = []
    for ln in log.splitlines():
        if ln == "@":
            shapes.append("")
        elif ln.startswith(":") and shapes:
            meta, _, path = ln.partition("\t")
            old_mode, new_mode, _old_sha, _new_sha, status = meta[1:].split()
            shapes[-1] += f"{status} {old_mode}>{new_mode} {path};"
    return shapes


def carry_problem(proof: dict, repo: Path, base: str, tip: str) -> tuple[str | None, int, int]:
    """``(problem, upstream, own)``: why *proof* cannot stand for *tip* (None when it can), the upstream commits between the base the
    proof ran over and the tip's base, and the own patches both sides share. *base* is the push's ``--base``."""
    head = proof.get("head")
    if not isinstance(head, str) or not _COMMIT_SHA.fullmatch(head):
        return (f"its head {str(head)[:24]!r} is not a full lowercase commit sha (produce the proof with this checkout's "
                "scripts/watched_pytest.py, which stamps it)"), 0, 0
    if _out(repo, "cat-file", "-t", f"{head}^{{commit}}") != "commit":
        return f"its head commit {head[:12]} is not in this repository (fetch it, or run again on the rebased tip)", 0, 0
    head_tree = _out(repo, "rev-parse", f"{head}^{{tree}}") or ""
    if head_tree != proof.get("tree"):
        return f"its tree {str(proof.get('tree'))[:12]} is not the tree of its head {head[:12]} ({head_tree[:12]})", 0, 0
    old_base = _out(repo, "merge-base", head, f"{base}^{{commit}}")
    new_base = _out(repo, "merge-base", tip, f"{base}^{{commit}}")
    if not old_base or not new_base:
        return f"the proof's head {head[:12]} or the tip shares no history with the base {base[:12]}", 0, 0
    if _run(repo, "merge-base", "--is-ancestor", old_base, new_base).returncode != 0:
        return (f"the proof's base {old_base[:12]} is not an ancestor of the tip's base {new_base[:12]}: "
                "the proof saw upstream work the tip does not build on"), 0, 0
    if old_base == new_base and _out(repo, "rev-parse", f"{tip}^{{tree}}") != head_tree:
        return f"the proof and the tip share their base {old_base[:12]} yet their trees differ, so the base did not move", 0, 0
    old_ids, new_ids = _own_patch_ids(repo, f"{old_base}..{head}"), _own_patch_ids(repo, f"{new_base}..{tip}")
    for ids in (old_ids, new_ids):
        if isinstance(ids, str):
            return ids, 0, 0
    old_shapes, new_shapes = _own_shapes(repo, f"{old_base}..{head}"), _own_shapes(repo, f"{new_base}..{tip}")
    if old_shapes is None or new_shapes is None:
        return f"git could not list the files the own commits touch between {old_base[:12]} and {head[:12]}", 0, 0
    if not old_ids:
        return f"the proof's head {head[:12]} has no commit of its own over its base {old_base[:12]}", 0, 0
    if old_ids != new_ids:
        if len(old_ids) != len(new_ids):
            detail = f"{len(new_ids)} own patch(es) at the tip against {len(old_ids)} in the proof"
        else:
            k = next(i for i, (a, b) in enumerate(zip(old_ids, new_ids), 1) if a != b)
            detail = (f"own patch {k} of {len(new_ids)} is not the one the proof ran: the patch or the lines around it changed "
                      "(an edit to it, or an upstream edit within its context lines), or the order did")
        return f"the tip's own commits are not the proof's: {detail}", 0, 0
    if old_shapes != new_shapes:
        if len(old_shapes) != len(new_shapes):
            detail = (f"{len(new_shapes)} own commit(s) at the tip against {len(old_shapes)} in the proof (the same patches, so an "
                      "empty commit was added or dropped)")
        else:
            k = next(i for i, (a, b) in enumerate(zip(old_shapes, new_shapes), 1) if a != b)
            detail = (f"own commit {k} of {len(new_shapes)} touches {new_shapes[k - 1][:80]!r} at the tip and "
                      f"{old_shapes[k - 1][:80]!r} in the proof (the same patch text, other paths, modes or statuses)")
        return f"the tip's own commits are not the proof's: {detail}", 0, 0
    upstream = _out(repo, "rev-list", "--count", f"{old_base}..{new_base}")
    return None, int(upstream or "0"), len(new_ids)
