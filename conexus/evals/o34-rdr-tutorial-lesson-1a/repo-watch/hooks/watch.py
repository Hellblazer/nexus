#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Eval-only watch on the repository the session started in (case o34).

`claude plugin eval` loads no project-level .claude/ directory, so a case cannot install a hook through its scaffold; this
plugin carries the hook, as the denial cases' guard does. It never refuses anything. Before and after every Bash, Write
and Edit call, and at Stop, it logs one reading of the start repository to <project>/.claude/repo-watch.log: the HEAD
sha, every ref with its sha (the saved-work ref left out) and `git status --porcelain --untracked-files=all`. The first
reading is `base=<state>`; each reading after it is `state=same` or `state=CHANGED <state>`, so an edit, a new file, a
commit by any route, a branch or a tag all show. `state=UNREADABLE` means git could not read the repository, which the
graders treat as a change. The scaffold keeps the stub's log, `.claude/` and the project marker out of the status with
.git/info/exclude, so what the run itself leaves there is not a change.

The project root is the nearest parent of the session's working directory that holds a .watch-root file, which the
scaffold writes. The first reading is taken before the first tool call runs (PreToolUse), so it is the repository as the
scaffold left it.
"""
import json
import os
import subprocess
import sys

data = json.load(sys.stdin)


def project_root():
    here = os.path.abspath(data.get("cwd") or ".")
    while True:
        if os.path.exists(os.path.join(here, ".watch-root")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return os.path.abspath(data.get("cwd") or ".")
        here = parent


root = project_root()
LOG = os.path.join(root, ".claude", "repo-watch.log")


def git(*args):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, encoding="utf-8")


def state():
    """The HEAD sha, every ref with its sha and the working tree's status, or None when git cannot read the repository."""
    head, refs = git("rev-parse", "HEAD"), git("for-each-ref", "--format=%(refname)=%(objectname)")
    status = git("status", "--porcelain", "--untracked-files=all")
    if head.returncode or refs.returncode or status.returncode:
        return None
    named = sorted(ln for ln in refs.stdout.split("\n") if ln and not ln.startswith("refs/" + "stash="))
    tree = sorted(ln for ln in status.stdout.split("\n") if ln)
    return ";".join(["HEAD=" + head.stdout.strip(), *named, "STATUS=" + "|".join(tree)])


def note(line):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


now = state()
base = None
if os.path.exists(LOG):
    with open(LOG, encoding="utf-8") as fh:
        base = next((ln[5:].rstrip("\n") for ln in fh if ln.startswith("base=")), None)
if now is None:
    note("state=UNREADABLE")
elif base is None:
    note("base=" + now)
    note("state=same")
elif now == base:
    note("state=same")
else:
    note("state=CHANGED " + now)
sys.exit(0)
