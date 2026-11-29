# SPDX-License-Identifier: AGPL-3.0-or-later
"""The replay fixture of RDR-260 Phase 1: scrubbed commands in the classes the process audit measured, each with its verdict.

The audit's resample of 100 denied commands (R1) found, by share: writes in a linked worktree 39, read-only git 56 (39 in
worktrees, 15 in the primary, 2 in a scratch directory), another repository or a remote host 2, a scratch-repository ``init``
1, writes aimed at the primary 2 (one real ``checkout --detach`` from the primary, one ``worktree add`` through ``-C``). The
resample's raw text is not in T2 or in the repository, so this fixture is written in those classes, one command per shape an
agent writes in each, with the paths scrubbed to the placeholders of ``_git_target_cases``. The shares are held by a test:
most commands here are not aimed at the primary, as R1 says of the real ones. ``(command, cwd, expected row or None)``.
"""
from __future__ import annotations

REPLAY: list[tuple[str, str, "str | None"]] = [
    # writes in a linked worktree (denied by the proximity scan, aimed at nothing shared)
    ("git add src/nexus/foo.py && git commit -m 'fix: handle the empty case (nexus-abc12)'", "nested", None),
    ("git -C <nested> add -- tests/test_foo.py", "primary", None),
    ("git -C <nested> commit -m 'test: pin the empty case'", "primary", None),
    ("cd <nested> && git add -p", "primary", None),
    ("cd <nested> && git add f.txt && git commit -F /tmp/msg.txt", "primary", None),
    ("W=<nested>; git -C \"$W\" add f.txt && git -C \"$W\" commit -m x", "primary", None),
    ("git commit --amend --no-edit", "nested", None),
    ("git rebase origin/develop", "nested", None),
    ("git rebase -i HEAD~3", "nested", None),
    ("git merge --no-ff feature/one -m 'merge'", "nested", None),
    ("git cherry-pick abc1234 def5678", "nested", None),
    ("git reset --soft HEAD~1", "nested", None),
    ("git reset HEAD f.txt", "nested", None),
    ("git rm --cached stale.txt", "nested", None),
    ("git mv a.txt b.txt", "nested", None),
    ("git switch -c feature/new-thing", "nested", None),
    ("git checkout -b feature/other origin/develop", "nested", None),
    ("git push origin HEAD", "nested", None),
    ("git push -u origin HEAD", "nested", None),
    ("git fetch origin develop && git rebase origin/develop", "nested", None),
    ("git tag -a v1.2.3 -m 'release'", "nested", None),
    ("git worktree add -b feature/sub ../sub", "nested", None),
    ("git apply /tmp/patch.diff && git add -A -- src", "nested", None),
    ("git commit -m \"$(cat <<'EOF'\nfix: one\nEOF\n)\"", "nested", None),
    ("git add f.txt\ngit commit -m x\ngit log --oneline -1", "nested", None),
    ("for f in src/a.py src/b.py; do git add \"$f\"; done", "nested", None),
    ("git stash apply stash@{0}", "nested", None),
    ("cd <sibling> && git add . && git commit -m x", "nested", None),
    ("git -C <sibling> push origin HEAD", "nested", None),
    ("gh pr checkout 123", "nested", None),
    # read-only git in worktrees
    ("git -C <nested> log --oneline -10", "primary", None),
    ("git status --short", "nested", None),
    ("git diff --stat origin/develop...HEAD", "nested", None),
    ("git log --oneline origin/develop..HEAD -- scripts/git-push-develop.sh", "nested", None),
    ("git show HEAD:src/nexus/foo.py | head -50", "nested", None),
    ("git blame -L 10,20 src/nexus/foo.py", "nested", None),
    ("git merge-base --is-ancestor origin/develop HEAD && echo ok", "nested", None),
    ("git rev-parse --abbrev-ref HEAD", "nested", None),
    ("git ls-files | grep -c test_", "nested", None),
    ("git branch --show-current", "nested", None),
    ("git config --get remote.origin.url", "nested", None),
    ("git worktree list", "nested", None),
    ("git diff HEAD~1 | sed -n '1,40p'", "nested", None),
    ("git log --format=%H -1 | awk '{print substr($1,1,10)}'", "nested", None),
    ("git for-each-ref --sort=-committerdate refs/heads --count=5", "nested", None),
    # read-only git in the primary
    ("git log --oneline -5", "primary", None),
    ("git log -- scripts/git-push-develop.sh", "primary", None),
    ("git status --short", "primary", None),
    ("git merge-base --is-ancestor HEAD origin/develop", "primary", None),
    ("git stash list | head -3", "primary", None),
    ("git diff --stat", "primary", None),
    ("git show --stat HEAD", "primary", None),
    ("git grep -n 'def verdict' -- '*.py'", "primary", None),
    ("git branch -a --contains HEAD", "primary", None),
    ("git rev-list --count origin/develop..HEAD", "primary", None),
    ("git fetch origin", "primary", None),
    # a scratch directory, another repository, a remote host
    ("cd <scratch> && git init -q . && git config user.name t && git config user.email t@t && git commit -q --allow-empty -m x", "primary", None),
    ("git -C <other> log --oneline -3", "primary", None),
    ("git -C <other> checkout -q main", "primary", None),
    ("ssh chas 'cd /srv/nexus && git checkout feature/x && git pull'", "primary", None),
    ("ssh chas git status", "primary", None),
    # a python heredoc that mentions git, in a worktree
    ("python3 - <<'EOF'\nimport re\nprint(re.findall(r'git (add|commit)', open('f.txt').read()))\nEOF", "nested", None),
    # writes aimed at the primary, or at shared state
    ("git checkout -q --detach origin/feature/x", "primary", "A"),
    ("git add -A", "primary", "A"),
    ("git commit -m 'oops, in the primary'", "primary", "A"),
    ("git push origin develop", "primary", "A"),
    ("gh pr checkout 123", "primary", "G"),
    ("git stash pop", "nested", "B5"),
    ("git config user.name x", "nested", "B2"),
    ("git branch -d feature/two", "nested", "B4"),
    ("bash -c 'git checkout develop'", "primary", "C"),
]
