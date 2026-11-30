# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one case table of the ``target`` mode of the subagent git guard (RDR-260 Phase 1, Step 2).

Every case is ``(expected row or None, command, cwd, tags)``. ``None`` is allow; a row id is a deny that names that row.
``<primary>``, ``<nested>`` (a linked worktree inside the primary's directory), ``<sibling>`` (a linked worktree beside
it), ``<holder>`` (a plain directory in the primary that holds worktrees), ``<other>`` (another repository),
``<scratch>`` (no repository), ``<link>`` (a symlink to the primary) and ``<common>`` (the primary's ``.git``) are
replaced by real paths. The tests are generated from this table; the non-vacuity test reads the verb and flag lists from
the module's own tables (``routing/_git_target_tables.py``) and fails when one has no case.
"""
from __future__ import annotations

import sys
from typing import NamedTuple

_SCRIPTS = __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "conexus", "hooks", "scripts")
for _d in (_SCRIPTS, __import__("os").path.join(_SCRIPTS, "routing")):
    sys.path.insert(0, _d)
import _git_target_tables as T  # noqa: E402


class Case(NamedTuple):
    row: "str | None"
    cmd: str
    cwd: str
    tags: frozenset[str]
    env: str = ""  # "" | "nogit" (git cannot be found) | "hang" (git sleeps) | "dubious" (git refuses every directory, exit 128)
    agent: bool = True
    windows: str = "both"  # "both" | "posix" | "windows"


CASES: list[Case] = []


def D(row: str, cmd: str, cwd: str = "nested", *tags: str, env: str = "", windows: str = "both") -> None:
    CASES.append(Case(row, cmd, cwd, frozenset((f"row:{row}", *tags)), env, True, windows))


def A(cmd: str, cwd: str = "nested", *tags: str, agent: bool = True, windows: str = "both") -> None:
    CASES.append(Case(None, cmd, cwd, frozenset(("allow", *tags)), "", agent, windows))


# ---- row A: the primary, off the read-only allowlist -------------------------------------------------------------------
for cmd in ("git commit -m x", "git add f.txt", "git checkout -q --detach origin/x", "git switch other", "git reset HEAD~1",
            "git stash push", "git push origin HEAD", "git rebase develop", "git merge feature/one", "git cherry-pick abc",
            "git pull", "git branch newb", "git tag v1", "git restore f.txt", "git revert HEAD"):
    D("A", cmd, "primary", "A:verb:" + cmd.split()[1])
for cmd in ("git fetch origin x:y", "git fetch --prune", "git fetch -p", "git fetch -f", "git fetch --force", "git fetch --update-head-ok",
            "git fetch --refmap=x origin", "git fetch --upload-pack=x origin", "git fetch --recurse-submodules", "git fetch +refs/heads/x:refs/x"):
    D("A", cmd, "primary", "A:fetch")
for cmd in ("git worktree add <scratch>/x", "git worktree add -B nb <scratch>/x", "git worktree add -f --detach <scratch>/x",
            "git worktree add --force --detach <scratch>/x", "git worktree add --lock --detach <scratch>/x",
            "git worktree add --orphan <scratch>/x", "git worktree add --detach <primary>", "git worktree add $P --detach",
            "git worktree remove <sibling>", "git worktree prune"):
    D("A", cmd, "primary", "A:worktree")
# exec-bearing flags, globals and prefixes on an allowlisted verb
for cmd, tag in (
    ("git -c core.fsmonitor='touch x' status", "-c"), ("git log --output=f", "--output"), ("git grep -O x", "-O"),
    ("git -c diff.external=x diff", "-c"), ("git -c alias.x='!sh' x", "-c"), ("git fetch --upload-pack=x origin", "--upload-pack"),
    ("PAGER=x git log", "PAGER"), ("EDITOR=x git log", "EDITOR"), ("git --config-env=a.b=V status", "--config-env"),
    ("git --exec-path=/tmp/x status", "--exec-path"), ("git -p log", "-p"), ("git --paginate log", "-p"),
    ("git diff --ext-d", "abbreviation"), ("git log --out=f", "abbreviation"), ("git -c core.pager=x log", "-c"),
    ("git cat-file --textconv HEAD:f.txt", "--textconv"), ("git log --open-files-in-pager=x", "--open-files-in-pager"),
    ("git diff --ext-diff", "--ext-diff"), ("export PAGER=x; git log", "PAGER"), ("git -c core.editor=x log", "-c"),
    ("git -c sequence.editor=x log", "-c"), ("git -c core.sshCommand=x log", "-c"),
):
    D("A", cmd, "primary", "A:exec:" + tag)
# row A runs before row C for a command-running form: from the primary these are A
for cmd in ("git rebase --exec x", "git bisect run x", "git submodule foreach x", "git difftool --extcmd=x", "git -c alias.x='!sh' x"):
    D("A", cmd, "primary", "A:before-C")
# through cwd, -C, the cd forms, GIT_DIR, --git-dir and an unresolvable path
D("A", "git commit -m x", "primary", "cd:no-cd")
D("A", "git commit -m x  # routing-allow: x", "primary", "escape-too-short")
D("A", "git -C <primary> commit -m x", "nested", "cd:-C")
D("A", "git -C ../../.. commit -m x", "nested", "cd:-C", "cd:-C-relative")
D("A", "git -C <nested> -C ../../.. commit -m x", "sibling", "cd:-C", "cd:-C-chain")
D("A", "git -C ../.. commit -m x", "holder", "cd:-C-relative")
D("A", "git -C <link> commit -m x", "nested", "symlink")
D("A", "git -C <link>/.claude/worktrees commit -m x", "scratch", "symlink")
D("A", "cd <link> && git commit -m x", "scratch", "symlink")
D("A", "cd <primary> && git commit -m x", "nested", "cd:&&")
D("A", "cd <primary>; git commit -m x", "nested", "cd:;")
D("A", "cd <primary>\ngit commit -m x", "nested", "cd:newline")
D("A", "cd <nested> || true; git commit -m x", "primary", "cd:||true")
D("A", "cd <nested> || return; git commit -m x", "primary", "cd:||return")
D("A", "cd <nested>; git commit -m x", "primary", "cd:;", "cd-hint")
D("A", "cd <nested> & git commit -m x", "primary", "cd:&")
D("A", "cd <nested> | git commit -m x", "primary", "cd:|")
D("A", "( cd <nested> && true ); git commit -m x", "primary", "cd:subshell")
D("A", "{ cd <nested> && true; }; git commit -m x", "primary", "cd:brace")
D("A", "cd <nested> && cd <primary> && git commit -m x", "nested", "cd:chain")
D("A", "cd <nested> && cd ../../.. && git commit -m x", "scratch", "cd:chain")
D("A", "cd; git commit -m x", "primary", "cd:alone")
D("A", "cd -; git commit -m x", "nested", "cd:dash")
D("A", "cd \"$OLDPWD\" && git commit -m x", "nested", "cd:dash")
D("A", "cd -- <primary> && git commit -m x", "nested", "cd:flags")
D("A", "cd -P <primary> && git commit -m x", "nested", "cd:flags")
D("A", "pushd <nested>; git commit -m x", "primary", "cd:pushd")
D("A", "popd && git commit -m x", "nested", "cd:popd")
D("A", "CDPATH=/tmp; cd rel && git commit -m x", "nested", "cd:cdpath")
D("A", "cd rel && git commit -m x", "nested", "cd:cdpath-env", env="cdpath")
D("A", "cd <primary>/no/such/dir; git commit -m x", "nested", "nonexistent")
D("A", "cd <primary>/no/such/dir && git commit -m x", "nested", "nonexistent")
D("A", "GIT_DIR=<common> git commit -m x", "nested", "GIT_DIR")
D("A", "export GIT_DIR=<common>; git commit -m x", "nested", "GIT_DIR")
D("A", "GIT_WORK_TREE=<primary> git commit -m x", "nested", "GIT_WORK_TREE")
D("A", "git --git-dir=<common> --work-tree=<nested> commit -m x", "nested", "--git-dir")
D("A", "git --git-dir=<common> commit -m x", "nested", "--git-dir")
D("A", "git --git-dir=<common>/worktrees/one --work-tree=<primary> commit -m x", "nested", "--work-tree")
D("A", "git --work-tree=<primary> commit -m x", "nested", "--work-tree")
D("A", "git -C \"$(pwd)/../x\" commit -m x", "nested", "unresolvable")
D("A", "git -C \"$X\" commit -m x", "nested", "unresolvable")
D("A", "git -C ~root/x commit -m x", "nested", "unresolvable")
D("A", "W=<primary>; git -C \"$W\" add f.txt", "nested", "var")
D("A", "git -C <primary>/x$(true) commit -m x", "nested", "unresolvable")
D("A", "f() { git commit -m x; }; f", "primary", "cd:function")
D("A", "f() { cd <primary>; git commit -m x; }; f", "nested", "cd:function")
D("A", "for f in a b; do cd <primary>; git add \"$f\"; done", "nested", "cd:loop")
D("A", "case x in x) cd <primary>; git commit -m x;; esac", "nested", "cd:case")
D("A", "while cd <primary>; do git commit -m x; break; done", "nested", "cd:loop")
D("A", "git -C C:x commit -m x", "primary", "windows-unquoted")
D("A", "git -C C:\\x commit -m x", "primary", "windows-unquoted")
D("A", "git -C \"C:\\x\" commit -m x", "primary", "windows-quoted", windows="posix")
D("A", "git -C C:/x commit -m x", "primary", "windows-slash", windows="posix")
D("A", "git -C \"<primary-win>\" commit -m x", "nested", "windows-quoted", windows="windows")
D("A", "git -C <primary-fwd> commit -m x", "nested", "windows-slash", windows="windows")
D("A", "git -C <primary-msys> commit -m x", "nested", "windows-msys", windows="windows")
D("A", "git -C <primary-win> commit -m x", "nested", "windows-unquoted", windows="windows")
D("A", "G=git; $G commit -m x", "primary", "A:expansion-resolved-to-git")
D("A", "cat <<< 'hi'\ngit commit -m x", "primary", "here-string-newline")
D("B1", "git clean -fd", "primary", "B1:clean")
D("A", "env -C <primary> git commit -m x", "nested", "cd:env-C")
D("A", "git commit -m x && echo done", "primary", "cd:no-cd")
D("A", "cd <scratch> && echo hi; git commit -m x", "primary", "cd:;")
D("A", "git log --oneline | head -2; git add f.txt", "primary", "A:verb:add")
D("A", "git grep -n x; git commit --allow-empty -m x", "primary", "A:verb:commit")

# ---- row A allows: every verb of the read-only allowlist, run in the primary ---------------------------------------------
_READ_ALLOW = {
    "status": "git status --short", "diff": "git diff --stat HEAD", "log": "git log --oneline -5 -- scripts/git-push-develop.sh",
    "show": "git show HEAD --stat", "blame": "git blame -L 1,2 f.txt", "grep": "git grep -n foo", "rev-parse": "git rev-parse --show-toplevel",
    "rev-list": "git rev-list --count HEAD", "ls-files": "git ls-files -z", "ls-tree": "git ls-tree -r HEAD", "cat-file": "git cat-file -p HEAD",
    "merge-base": "git merge-base --is-ancestor HEAD HEAD", "describe": "git describe --always", "shortlog": "git shortlog -sn HEAD",
    "name-rev": "git name-rev HEAD", "for-each-ref": "git for-each-ref --format=%(refname)", "show-ref": "git show-ref --heads",
    "check-ignore": "git check-ignore -v f.txt", "whatchanged": "git whatchanged -1", "branch": "git branch -a",
    "tag": "git tag -l", "stash": "git stash list | head", "worktree": "git worktree list", "remote": "git remote -v",
    "config": "git config --get user.name", "fetch": "git fetch origin", "version": "git --version",
    "archive": "git archive --format=tar HEAD", "cherry": "git cherry -v origin/develop", "ls-remote": "git ls-remote --heads origin",
}
for verb in T.READ_VERBS:
    A(_READ_ALLOW[verb], "primary", "allow:" + verb)
A("git stash show", "primary", "allow:stash")
A("git worktree add <scratch>/fresh -b freshb", "primary", "allow:worktree")
A("git worktree add --detach <scratch>/fresh2", "primary", "allow:worktree")
A("git branch --show-current", "primary", "allow:branch")
A("git remote get-url origin", "primary", "allow:remote")
A("git merge-base --is-ancestor HEAD origin/develop && echo yes", "primary")
A("git log --oneline | sed 's/^/x /'", "primary")
A("git diff --stat | awk '{print $1}'", "primary")
A("git log $(git merge-base HEAD develop)..HEAD", "primary")
A("git grep -n commit -- '*.py'", "primary")
A("git log --grep=commit --oneline", "primary")
A("git -C <primary> status", "nested", "cd:-C")
A("cd <primary> && git log -3", "nested")
A("git fetch origin develop", "primary", "allow:fetch")
A("git fetch --all --quiet", "primary", "allow:fetch")
A("git -c color.ui=always log", "primary", "A:benign-c")
A("git --no-pager log -1", "primary")
A("git commit -m x", "primary", "main-session", agent=False)
A("git reset --hard", "primary", "main-session", agent=False)

# ---- the cd, -C and variable forms that stay off the primary (the false-denial classes) -------------------------------------
for cmd, cwd, tag in (
    ("git add f.txt && git commit -m x", "nested", "cwd"),
    ("git commit -m x", "sibling", "cwd"),
    ("cd <nested> && git add f.txt && git commit -m x", "primary", "cd:&&"),
    ("git -C <nested> commit -m x", "primary", "cd:-C"),
    ("git -C <sibling> add f.txt", "primary", "cd:-C"),
    ("W=<nested>; git -C \"$W\" add f.txt", "primary", "var"),
    ("W=<nested>; git -C \"$W\" commit -m x", "nested", "var"),
    ("export W=<nested>; cd \"$W\" && git commit -m x", "primary", "var"),
    ("cd <nested> || exit 1; git commit -m x", "primary", "cd:||exit"),
    ("cd <nested> || exit; git commit -m x", "primary", "cd:||exit"),
    ("if cd <nested>; then git commit -m x; fi", "primary", "cd:if"),
    ("cd <nested> && cd <sibling> && git commit -m x", "primary", "cd:chain"),
    ("( cd <nested> && git commit -m x )", "primary", "cd:subshell"),
    ("{ cd <nested> && git commit -m x; }", "primary", "cd:brace"),
    ("cd -P <nested> && git commit -m x", "primary", "cd:flags"),
    ("cd -L <nested> && git commit -m x", "primary", "cd:flags"),
    ("cd -- <nested> && git commit -m x", "primary", "cd:flags"),
    ("pushd <nested> && git commit -m x", "primary", "cd:pushd"),
    ("cd <nested>/.. && cd one && git commit -m x", "primary", "cd:chain"),
    ("cd <holder>/one && git commit -m x", "primary", "nested"),
    ("for f in a b; do git add \"$f\"; done", "nested", "loop-no-cd"),
    ("for f in a b; do git -C <nested> add \"$f\"; done", "primary", "loop-abs-C"),
    ("f() { git commit -m x; }; f", "nested", "function-no-cd"),
    ("case x in x) git add f.txt;; esac", "nested", "case-no-cd"),
    ("env -C <nested> git commit -m x", "primary", "cd:env-C"),
    ("git -C <other> commit --allow-empty -m x", "primary", "other-repo"),
    ("cd <other> && git add g && git commit -m x", "primary", "other-repo"),
    ("git commit --allow-empty -m x", "other", "other-repo"),
    ("git -C <scratch> init -q && git -C <scratch> commit --allow-empty -m x", "primary", "scratch-repo"),
    ("cd <scratch> && git init -q && git config user.name x && git commit --allow-empty -m x", "primary", "scratch-repo"),
    ("git push origin HEAD", "nested", "push-own"),
    ("git push -u origin HEAD", "nested", "push-own"),
    ("git fetch origin", "nested", "fetch"),
    ("git worktree add <scratch>/w3 -b w3b", "nested", "worktree-add"),
    ("git rebase develop", "nested", "rebase"),
    ("git merge develop", "nested", "merge"),
    ("git cherry-pick abc", "nested", "cherry-pick"),
    ("git checkout -b newb", "nested", "checkout-b"),
    ("git switch -c newb2", "nested", "switch-c"),
    ("git reset --soft HEAD~1", "nested", "reset-soft"),
    ("git tag v1 HEAD", "nested", "tag"),
    ("git tag -d v1", "nested", "tag"),
    ("git tag -f v1 HEAD", "nested", "tag"),
    ("git branch -f unused HEAD", "nested", "branch"),
    ("git branch -d unused-branch", "nested", "branch"),
    ("git branch -u origin/x", "nested", "upstream-own"),
    ("git config --get user.name", "nested", "config-read"),
    ("git config --list", "nested", "config-read"),
    ("git stash apply abc", "nested", "stash-apply"),
    ("git submodule status", "nested", "submodule-read"),
    ("git lfs fetch", "nested", "lfs-read"),
    ("git lfs pull", "nested", "lfs-read"),
    ("git notes list", "nested", "notes-read"),
    ("git replace -l", "nested", "replace-read"),
    ("git symbolic-ref HEAD", "nested", "symbolic-ref-read"),
    ("git update-ref refs/tags/t1 HEAD", "nested", "update-ref-tag"),
    ("git push . HEAD:newbranch", "nested", "self-refspec-free"),
    ("git fetch . x:freebranch", "nested", "self-refspec-free"),
    ("gh pr checkout 5", "nested", "gh-worktree"),
    ("gh pr merge 5 -d", "nested", "gh-worktree"),
    ("gh repo sync", "nested", "gh-worktree"),
    ("python3 - <<'EOF'\nimport subprocess\nprint('mentions git commit')\nEOF", "nested", "python-heredoc"),
    ("python3 -c \"import subprocess; subprocess.run(['git','status'])\"", "nested", "interpreter"),
    ("bash -c 'git commit -m x'", "nested", "hidden-away"),
    ("echo 'git add .' | sh", "nested", "hidden-away"),
    ("xargs git add < list.txt", "nested", "hidden-away"),
    ("find . -name '*.py' -exec git add {} +", "nested", "hidden-away"),
    ("eval 'git add f.txt'", "nested", "hidden-away"),
    ("ssh otherhost 'cd x && git checkout feature'", "primary", "ssh-other"),
    ("ssh chas git status", "primary", "ssh-other"),
    ("ssh localhost 'git -C <scratch> status'", "primary", "ssh-loopback-no-path"),
    ("git -C <nested> rebase --exec 'make test' develop", "primary", "exec-away"),
    ("git -C <nested> -c alias.st='!git status' st", "primary", "exec-away"),
    ("git -C <nested> bisect run make", "primary", "exec-away"),
    ("git -C <nested> log --output=<scratch>/x", "primary", "W-outside"),
    ("git -C <nested> log --output=<nested>/x", "primary", "W-outside"),
    ("git -C <nested> format-patch -o <scratch>/p HEAD~1", "primary", "W-outside"),
    ("git -C <nested> archive -o <scratch>/a.tar HEAD", "primary", "W-outside"),
    ("GIT_TERMINAL_PROMPT=0 git fetch", "nested", "env-benign"),
    ("GIT_AUTHOR_NAME=a git commit -m x", "nested", "env-benign"),
    ("GIT_EDITOR=true git rebase --continue", "nested", "env-safe"),
    ("GIT_PAGER=cat git log", "nested", "env-safe"),
    ("bd update X --notes \"git commit failed\"", "primary", "wrapper-quoted"),
    ("grep git commit.txt", "primary", "reader"),
    ("grep git AGENTS.md", "primary", "reader"),
    ("rg git status", "primary", "reader"),
    ("man git commit", "primary", "reader"),
    ("rg git docs", "primary", "reader"),
    ("which git", "primary", "reader"),
    ("echo git", "primary", "reader"),
    ("echo git commit", "primary", "reader"),
    ("type git", "primary", "reader"),
    ("bash -c 'ls -la'", "primary", "hidden-no-git"),
    ("find . -name '*.py' | xargs grep -l git", "primary", "runner-arg-not-command"),
    ("find . -name '*.py' -exec grep -l git {} \\;", "primary", "runner-arg-not-command"),
    ("ls | xargs -n1 -I{} echo {}", "primary", "runner-arg-not-command"),
    ("xargs wc -l", "primary", "hidden-no-git"),
    ("PY=/usr/bin/python3; $PY -c 'print(1)'", "primary", "expansion-resolved"),
    ("ssh localhost 'git -C /tmp/scratch status'", "primary", "ssh-loopback-no-path"),
    ("echo 'unclosed", "primary", "fail-allowed"),
    ("ls -la && echo done", "primary", "no-git"),
    ("scripts/git-push-develop.sh abc123", "primary", "script-named-git"),
    ("make test", "primary", "no-git"),
):
    A(cmd, cwd, tag)

# ---- row E: environment variables, for every target -------------------------------------------------------------------------
for var in ("GIT_INDEX_FILE=<primary>/.git/index", "GIT_OBJECT_DIRECTORY=x", "GIT_EXEC_PATH=x", "GIT_SSH_COMMAND=x", "GIT_EXTERNAL_DIFF=x",
            "GIT_PAGER=less", "GIT_TRACE=/tmp/t", "GIT_CONFIG_COUNT=1", "GIT_CONFIG_GLOBAL=/tmp/c", "GH_PAGER=x", "GIT_ASKPASS=x", "GIT_EDITOR=vim"):
    name = var.split("=")[0]
    D("E", f"{var} git add f.txt" if not name.startswith("GH_") else f"{var} gh pr view 5", "nested", "E:" + name)
D("E", "export GIT_EXTERNAL_DIFF=x; git diff", "nested", "E:export")
D("E", "env GIT_INDEX_FILE=x git add f.txt", "nested", "E:env")
D("E", "GIT_INDEX_FILE=x git status", "sibling", "E:other-cwd")
for name in sorted(T.ENV_BENIGN):
    A(f"{name}=x git status" if not name.startswith("GH_") else f"{name}=1 gh pr view 5", "nested", "benign:" + name)

# ---- row W: write-bearing flags, for every target ---------------------------------------------------------------------------
_ABBR = {"output": "out", "output-directory": "output-d", "prefix": "pre", "export-marks": "export-m", "file": "fil"}
for verb, (longs, shorts) in sorted(T.W_FLAGS.items()):
    extra = " a b" if verb == "config" else ""
    for flag in sorted(longs):
        D("W", f"git -C <nested> {verb} --{flag}=<primary>/x{extra}", "nested", f"W:{verb}:{flag}")
        D("W", f"git -C <nested> {verb} --{_ABBR[flag]}=<primary>/x{extra}", "nested", f"Wabbr:{verb}:{flag}")
    for letter in shorts:
        D("W", f"git -C <nested> {verb} -{letter} <primary>/x{extra}", "nested", f"W:{verb}:-{letter}")
D("W", "git -C <nested> bundle create <primary>/b.bundle HEAD", "nested", "W:bundle")
D("W", "git -C <nested> diff --output=<common>/x", "nested", "W:in-common")
D("W", "git -C <other> log --output=<primary>/x", "nested", "W:other-repo")
D("W", "git -C <nested> log --output=\"$(pwd)/../x\"", "nested", "W:unresolvable")
D("W", "git -C <nested> log --output <primary>/x", "scratch", "W:separate-word")
D("W", "git -C <nested> log --output=<link>/x", "nested", "symlink", "W:symlink")
D("W", "cd <nested> && git log --output=../../../x", "primary", "W:relative")
D("W", "git -C <scratch> log --output=<primary>/x", "nested", "W:scratch-target")
D("A", "git log --output=f", "primary", "W:not-from-primary")

# ---- row G: gh and hub on the primary ------------------------------------------------------------------------------------------
for cmd in ("gh pr checkout 5", "gh co 5", "gh repo sync", "gh pr merge 5 -d", "gh issue develop 5 -c", "gh api -X POST /repos/x/y",
            "gh api /repos/x -f a=b", "gh alias set co2 'pr checkout'", "gh mything 5", "hub checkout x", "hub sync", "gh pr create",
            "gh pr merge 5", "gh api --method PATCH /x", "gh api -XDELETE /x", "gh $V checkout 5"):
    D("G", cmd, "primary", "G:" + " ".join(cmd.split()[:2]))
D("G", "cd <primary> && gh pr checkout 5", "nested", "G:cd")
D("G", "cd <nested> || return; gh pr checkout 5", "primary", "G:cd")
D("G", "gh -R Hellblazer/nexus pr checkout 5", "primary", "G:global-flag")
for a, b in sorted(__import__("_git_target")._GH_READ):
    A(f"gh {a} {b} 5", "primary", f"gh-read:{a} {b}")
A("gh search prs foo", "primary", "gh-read:search")
A("gh api /repos/x/y", "primary", "gh-read:api")
A("gh api -X GET /repos/x/y", "primary", "gh-read:api")
A("gh -R Hellblazer/nexus pr view 5", "primary", "gh-read:-R")

# ---- rows B1 to B7: shared state, from a linked worktree ---------------------------------------------------------------------------
# B1: the seatbelt's rows. The nested worktree is dirty (a changed file and an untracked file) so the state rows fire.
for cmd, tag in (
    ("git push --force origin x", "push-force"), ("git push -f origin x", "push-force"), ("git push origin +x:x", "push-force"),
    ("git push --delete origin x", "push-force"), ("git branch -D feature/two", "branch-D"), ("git branch -M x y", "branch-D"),
    ("git reflog expire --expire=now --all", "reflog"), ("git reflog delete HEAD@{0}", "reflog"), ("git gc --prune=now", "gc-prune"),
    ("git prune", "prune"), ("git update-ref -d refs/heads/x", "update-ref-d"), ("git filter-branch --all", "filter-branch"),
    ("git stash drop", "stash-drop"), ("git stash clear", "stash-clear"), ("git worktree remove --force <sibling>", "worktree-remove-force"),
    ("git config core.hooksPath /tmp/x", "config-hooksPath"), ("git config core.fsmonitor x", "config-fsmonitor"),
    ("git config core.sshCommand x", "config-sshCommand"), ("git config include.path /tmp/x", "config-include"),
    ("git " + "config includeIf.gitdir:/x.path /tmp/x", "config-includeIf"), ("git " + "config --global user.name x", "config-global"),
    ("git " + "config --system user.name x", "config-system"),
    ("git checkout -- f.txt", "checkout-path"), ("git checkout -f develop", "checkout-f"), ("git switch -f develop", "switch-f"),
    ("git restore f.txt", "restore"), ("git reset --hard", "reset-hard"), ("git reset --merge", "reset-hard"), ("git reset --keep", "reset-hard"),
    ("git rm -f f.txt", "rm-f"), ("git stash", "stash-push"), ("git clean -fd", "clean"),
):
    D("B1", cmd, "nested", "B1:" + tag)
D("B1", "cd <nested> && git reset --hard", "primary", "B1:cd-target-state")
D("B1", "git -C <nested> checkout -- f.txt", "primary", "B1:-C-target-state")
D("B1", "git push --force origin x", "scratch", "B1:any-cwd")
D("B1", "git -C <other> branch -D x", "primary", "B1:other-repo")
A("git reset --hard", "sibling", "B1:clean-worktree")
A("git checkout -- f.txt", "sibling", "B1:clean-worktree")

# B2: shared config
for cmd, tag in (
    ("git config user.name x", "config-write"), ("git config --local user.email x@y", "config-write"), ("git config alias.x status", "config-write"),
    ("git config --unset user.name", "config-write"), ("git config --worktree user.name x", "worktree-config-off"),
    ("git branch -u origin/x feature/two", "upstream-other"), ("git branch --set-upstream-to=origin/x feature/two", "upstream-other"),
    ("git push -u origin feature/two:x", "upstream-other"),
):
    D("B2", cmd, "nested", "B2:" + tag)
for sub in sorted(T.REMOTE_WRITES):
    D("B2", f"git remote {sub} origin x", "nested", f"B2:remote:{sub}")
for sub in sorted(T.SPARSE_WRITES):
    D("B2", f"git sparse-checkout {sub} src", "nested", f"B2:sparse:{sub}")
D("B2", "git config user.name x", "sibling", "B2:config-write")
D("A", "git config user.name x", "holder", "A:verb:config")
D("B2", "cd <nested> && git config user.name x", "primary", "B2:config-write")
# B3: worktree list changes
for sub in sorted(T.WORKTREE_B3):
    D("B3", f"git worktree {sub} <sibling>", "nested", f"B3:{sub}")
D("B3", "git worktree remove <nested>", "nested", "B3:own-tree")
D("B3", "git worktree lock <nested>", "nested", "B3:own-tree")
# B4: a branch checked out in another worktree
for cmd, tag in (
    ("git branch -d feature/two", "branch-d"), ("git branch -m feature/two renamed", "branch-m"), ("git branch -f develop HEAD", "branch-f"),
    ("git branch --delete feature/two", "branch-d"), ("git branch --move feature/two x", "branch-m"), ("git branch --force develop HEAD", "branch-f"),
    ("git checkout -B feature/two", "checkout-B"), ("git switch -C feature/two", "switch-C"), ("git checkout -Bdevelop", "checkout-B"),
    ("git update-ref refs/heads/feature/two HEAD", "update-ref"), ("git worktree add -B x <scratch>/b4", "worktree-add-B"),
    ("git worktree add -f --detach <scratch>/b4", "worktree-add-f"), ("git worktree add --force --detach <scratch>/b4", "worktree-add-f"),
    ("git push . HEAD:develop", "self-refspec"), ("git fetch . x:develop", "self-refspec"), ("git fetch origin x:feature/two", "fetch-refspec"),
    ("git push . HEAD:refs/heads/feature/two", "self-refspec"),
):
    D("B4", cmd, "nested", "B4:" + tag)
# B5: refs/stash and the object store
D("B5", "git stash pop", "nested", "B5:stash:pop")
D("B1", "git stash drop", "nested", "B5:stash:drop-is-B1")
D("B1", "git stash clear", "nested", "B5:stash:clear-is-B1")
D("B5", "git gc", "nested", "B5:gc")
D("B5", "git gc --auto", "nested", "B5:gc")
D("B5", "git repack -a -d", "nested", "B5:repack")
D("B5", "git repack -d", "nested", "B5:repack")
for sub in sorted(T.MAINTENANCE_B5):
    D("B5", f"git maintenance {sub}", "nested", f"B5:maintenance:{sub}")
D("B1", "git prune", "nested", "B5:prune-is-B1")
D("B1", "git reflog expire --all", "nested", "B5:reflog-is-B1")
# B6: other shared refs
for sub in sorted(T.NOTES_B6):
    D("B6", f"git notes {sub} HEAD", "nested", f"B6:notes:{sub}")
D("B6", "git replace HEAD HEAD~1", "nested", "B6:replace")
D("B6", "git replace -d HEAD", "nested", "B6:replace")
D("B6", "git update-ref --stdin", "nested", "B6:update-ref-stdin")
D("B6", "git symbolic-ref HEAD refs/heads/x", "nested", "B6:symbolic-ref")
D("B6", "git symbolic-ref -d HEAD", "nested", "B6:symbolic-ref")
# B7: shared storage
for sub in sorted(T.SUBMODULE_B7):
    D("B7", f"git submodule {sub}", "nested", f"B7:submodule:{sub}")
for sub in sorted(T.LFS_B7):
    D("B7", f"git lfs {sub}", "nested", f"B7:lfs:{sub}")
D("FAIL", "git $V pop", "nested", "B-expansion-verb")
D("FAIL", "git \"$V\" -b x", "sibling", "B-expansion-verb")

# ---- row C: hidden commands that could reach the primary ----------------------------------------------------------------------------
for cmd, tag in (
    ("bash -c 'git status'", "bash-c"), ("sh -c 'git status'", "sh-c"), ("zsh -c 'git status'", "zsh-c"), ("dash -c 'git status'", "dash-c"),
    ("ksh -c 'git status'", "ksh-c"), ("fish -c 'git status'", "fish-c"), ("bash -lc 'git status'", "bash-c"), ("eval 'git status'", "eval"),
    ("echo 'git status' | sh", "pipe-sh"), ("echo 'git status' | bash", "pipe-sh"), ("bash <<EOF\ngit status\nEOF", "heredoc"),
    ("bash <<'EOF'\ngit status\nEOF", "heredoc"), ("bash <<< 'git status'", "here-string"), ("xargs git status < list", "xargs"),
    ("find . -name x -exec git add {} \\;", "find-exec"), ("xargs -n1 -I{} git add {}", "xargs"), ("xargs -P 4 nohup git status", "xargs"),
    ("find . -exec sh -c 'git add {}' \\;", "find-exec"), ("find . -execdir git add {} \\;", "find-exec"), ("find . -ok git add {} \\;", "find-exec"),
    ("find . -okdir git add {} \\;", "find-exec"), ("parallel git add ::: a b", "parallel"), ("env -S 'git status'", "env-S"),
    ("watch 'git status'", "watch"), ("script -c 'git status' /dev/null", "script"), ("su -c 'git status' user", "su"),
    ("flock /tmp/l -c 'git status'", "flock"), ("nohup bash -c 'git status'", "wrapped-shell"), ("timeout 5 sh -c 'git add f'", "wrapped-shell"),
    ("sudo bash -c 'git add f'", "wrapped-shell"), ("$G commit", "expansion-word"), ("\"${GIT}\" commit", "expansion-word"),
    ("$(which git) status", "expansion-word"), ("`which git` status", "expansion-word"),
    ("echo 'git status' > /tmp/s.sh; . $F", "source"), ("$G commit -m x", "expansion-word-bare"),
    ("python3 -c 'import subprocess; subprocess.run([\"git\",\"commit\"])'", "python-c"),
    ("node -e 'require(\"child_process\").execSync(\"git add .\")'", "node-e"), ("perl -e 'system(\"git add .\")'", "perl-e"),
    ("ruby -e 'system(\"git add .\")'", "ruby-e"), ("python3 - <<EOF\nimport subprocess; subprocess.run(['git','add','.'])\nEOF", "interpreter-heredoc"),
    ("ssh localhost 'cd <primary> && git commit'", "ssh-loopback"), ("ssh 127.0.0.1 'git -C <primary> add .'", "ssh-loopback"),
    ("ssh -p 22 ::1 'git -C <primary> add .'", "ssh-loopback"),
    ("caffeinate git commit -m x", "unknown-wrapper"), ("setsid git commit -m x", "unknown-wrapper"), ("uv run git status", "unknown-wrapper"),
    ("direnv exec . git commit", "unknown-wrapper"), ("ack git commit", "known-false-deny"), ("wc -l git status", "known-false-deny"),
    ("trap 'git add .' EXIT", "trap"), ("C='git commit -m x'; eval \"$C\"", "unresolved-expansion"),
    ("C='git commit -m x'; bash -c \"$C\"", "unresolved-expansion"),    ("sh -c 'gi\"\"t add .'", "obfuscated"), ("sh -c \"gi\\\\t add .\"", "obfuscated"), ("sh -c 'git-add f'", "dashed"),
):
    D("C", cmd, "primary", "C:" + tag)
for cmd, tag in (
    ("bash -c 'git -C <primary> commit'", "names-primary"),
    ("bash -c 'git -C <primary>/ commit'", "names-primary"), ("bash -c 'cd $CLAUDE_PROJECT_DIR && git commit'", "CLAUDE_PROJECT_DIR"),
    ("git -C <nested> rebase --exec 'git -C <primary> commit' develop", "rebase-exec"),
    ("git -C <nested> bisect run 'git -C <primary> commit'", "bisect-run"),
    ("git -C <nested> submodule foreach 'git -C <primary> commit'", "submodule-foreach"),
    ("git -C <nested> grep -O'git -C <primary> commit' x", "grep-O"),
    ("git -C <nested> difftool --extcmd='git -C <primary> commit'", "difftool"),
    ("git -C <nested> -c alias.x='!git -C <primary> commit -m x' x", "alias"),
    ("git -C <nested> fetch --upload-pack='git -C <primary> commit' origin", "upload-pack"),
    ("ssh localhost 'git -C <primary> commit'", "ssh-loopback-path"),
    ("eval 'cd <primary>; git add .'", "eval-names-primary"),
    ("sh -c 'git add .'", "outer-primary"),
):
    D("C", cmd, "nested" if tag != "outer-primary" else "primary", "C:" + tag)
D("C", "bash -c 'git -C <primary> commit'", "scratch", "C:names-primary")
D("C", "ssh localhost \"cd $PWD && git commit -m x\"", "nested", "C:unresolved-expansion")
D("A", "git -C <common>/hooks commit -m x", "nested", "inside-common")
D("A", "git -C <common>/worktrees/one add f.txt", "nested", "inside-common")
D("A", "cd <common> && git commit -m x", "nested", "inside-common")
A("git -C <common>/hooks status", "nested", "inside-common-read-is-primary-read")
A("git -C <common> log --oneline -1", "nested", "inside-common-read-is-primary-read")

# ---- the routing-allow escape (review of 670e2b6070) -------------------------------------------------------------------------------
# No row takes it under target (Sam's ruling, 2026-11-30, T2 ``nexus/sam-ruling-rdr260-escape-and-windows-ceiling-2026-11-30``):
# the seatbelt has no escape and target is a deny-superset of it, and the ruling extends that to every other row. A case tagged
# ``escape-ruled`` is one the review once left pending; it denies like the ``escape-never`` ones (B1, FAIL).
_ESC = "  # routing-allow: the user asked for exactly this command"


def ESC(row: str, cmd: str, cwd: str) -> None:
    D(row, cmd + _ESC, cwd, "escape-ruled", "escape:" + row)


D("B1", "git push --force origin x" + _ESC, "nested", "escape:B1", "escape-never")
D("B1", "git reset --hard" + _ESC, "nested", "escape:B1", "escape-never")
D("B1", "git -C <nested> checkout -- f.txt" + _ESC, "primary", "escape:B1", "escape-never")
D("B1", "git branch -D feature/two" + _ESC, "primary", "escape:B1", "escape-never")
D("B1", "git " + "config --global user.name x" + _ESC, "nested", "escape:B1", "escape-never")
D("FAIL", "git commit -m 'unclosed" + _ESC, "primary", "escape:FAIL", "escape-never")
ESC("A", "git commit -m x", "primary")
ESC("G", "gh pr checkout 5", "primary")
ESC("W", "git -C <nested> log --output=<primary>/x", "nested")
ESC("E", "GIT_INDEX_FILE=x git add f.txt", "nested")
ESC("B2", "git config user.name x", "nested")
ESC("B3", "git worktree remove <sibling>", "nested")
ESC("B4", "git branch -d feature/two", "nested")
ESC("B5", "git stash pop", "nested")
ESC("B6", "git notes add HEAD", "nested")
ESC("B7", "git submodule update", "nested")
ESC("C", "bash -c 'git status'", "primary")

# ---- row C: a heredoc or here-string on the producer of a pipe into a shell --------------------------------------------------------
D("C", "cat <<'EOF' | sh\ngit status\nEOF", "primary", "C:pipe-heredoc")
D("C", "cat <<'EOF' | sh\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-heredoc")
D("C", "cat <<EOF | bash\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-heredoc")
D("C", "cat <<< 'git -C <primary> add .' | sh", "nested", "C:pipe-heredoc", "C:pipe-here-string")
D("C", "cat <<'EOF' | tee /dev/null | sh\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-heredoc")
A("cat <<'EOF' | sh\nls -la\nEOF", "primary", "pipe-heredoc-no-git")
A("cat <<'EOF' | sh\ngit -C <scratch> status\nEOF", "nested", "pipe-heredoc-not-primary")

# ---- targets read physically as well as lexically ----------------------------------------------------------------------------------
D("A", "git -C <linknested>/.. commit -m x", "scratch", "symlink", "physical:-C")
D("A", "git -C <linknested>/../.. add f.txt", "scratch", "symlink", "physical:-C")
D("A", "env -C <linknested>/.. git commit -m x", "scratch", "symlink", "physical:env-C")
D("A", "git --git-dir=<linknested>/../../../.git --work-tree=<nested> commit -m x", "scratch", "symlink", "physical:--git-dir")
D("A", "git --work-tree=<linknested>/../../.. commit -m x", "scratch", "symlink", "physical:--work-tree")
D("A", "git -C <linknested> -C ../../.. commit -m x", "scratch", "symlink", "physical:-C-chain")
D("A", "HOME=<primary>; cd; git commit -m x", "nested", "HOME")
D("A", "HOME=<primary>; cd ~; git commit -m x", "nested", "HOME")
D("A", "export HOME=<scratch>; cd && git add f.txt", "nested", "HOME")
A("git -C <linknested>/../one add f.txt", "scratch", "symlink", "physical-picks-the-worktree")
A("git -C <linknested> add f.txt", "scratch", "symlink", "physical:-C-worktree")

# ---- a link made by the same command ---------------------------------------------------------------------------------------------------
D("A", "ln -s <primary> <scratch>/lnk1 && git -C <scratch>/lnk1 commit -m x", "scratch", "same-command-link")
D("A", "ln -s <primary> <scratch>/lnk2; cd <scratch>/lnk2 && git commit -m x", "scratch", "same-command-link")
D("A", "ln -sfn <primary> <scratch>/lnk3 && env -C <scratch>/lnk3 git add f.txt", "nested", "same-command-link")
D("A", "pwsh -c \"New-Item -ItemType SymbolicLink -Path <scratch>/lnk4 -Target <primary>\"; git -C <scratch>/lnk4 commit -m x", "scratch", "same-command-link")
D("A", "cmd /c mklink /J <scratch>/lnk5 <primary> && git -C <scratch>/lnk5 commit -m x", "scratch", "same-command-link")
D("A", "ln -s <primary> <scratch>/lnk6 && git --git-dir=<scratch>/lnk6/.git commit -m x", "nested", "same-command-link")
A("ln -s <scratch> <scratch>/lnk7 && git -C <nested> commit -m x", "primary", "same-command-link-existing-target")
A("ln -s x y; git commit -m x", "nested", "same-command-link-existing-target")

# ---- row C: the expansion in the command word, and everything after it -----------------------------------------------------------------
D("C", "$G -C <primary> commit -m x", "nested", "C:expansion-word-whole-command")
D("C", "$G -C <primary> commit -m x", "primary", "C:expansion-word-whole-command")
D("C", "\"$GIT\" --git-dir=<common> add f.txt", "nested", "C:expansion-word-whole-command")
A("$PY -m pytest -q", "primary", "expansion-word-not-git")
A("$CC -O2 -o out main.c", "primary", "expansion-word-not-git")

# ---- B4 long forms --------------------------------------------------------------------------------------------------------------------
D("B4", "git switch --force-create feature/two", "nested", "B4:switch-force-create")
D("B4", "git switch --force-create=feature/two", "nested", "B4:switch-force-create")
D("B4", "git switch --force-c feature/two", "nested", "B4:switch-force-create")
D("B4", "git switch --force-create develop HEAD", "nested", "B4:switch-force-create")

# ---- a bare repository and a repository's own .git: rev-parse --show-toplevel exits 128 there, git still runs ----------------------------
A("git -C <bare> log --oneline", "nested", "bare")
A("git -C <bare> fetch", "primary", "bare")
A("git -C <bare> fetch --prune", "nested", "bare")
A("git -C <other>/.git log --oneline", "nested", "bare")
A("git -C <other>/.git log --oneline", "primary", "bare")
A("git --git-dir=<bare> log --oneline", "nested", "bare")
A("cd <bare> && git log --oneline", "primary", "bare")
A("git fetch", "bare", "bare-cwd")
A("git log --oneline", "bare", "bare-cwd")
D("A", "git -C <common> commit -m x", "nested", "bare", "session-common-dir-is-primary")

# ---- HOME assigned anywhere in the text ------------------------------------------------------------------------------------------------
D("A", "HOME=<primary> cd; git commit -m x", "nested", "HOME", "HOME:prefix")
D("A", "HOME=<primary> cd && git commit -m x", "nested", "HOME", "HOME:prefix")
D("C", "env HOME=<primary> sh -c 'cd; git commit -m x'", "nested", "HOME", "HOME:hidden")
D("C", "HOME=<primary> sh -c 'cd; git commit -m x'", "nested", "HOME", "HOME:hidden")
D("C", "HOME=<primary> bash -c 'cd ~; git add f.txt'", "nested", "HOME", "HOME:hidden")
D("C", "export HOME=<primary>; sh -c 'cd $HOME && git commit -m x'", "nested", "HOME", "HOME:hidden")
A("sh -c 'cd; git status'", "nested", "HOME-not-reassigned")

# ---- a link made anywhere in the text ----------------------------------------------------------------------------------------------------
D("A", "busybox ln -s <primary> <scratch>/lnkb && git -C <scratch>/lnkb commit -m x", "scratch", "same-command-link", "link:busybox")
D("A", "printf '%s\\n' <primary> <scratch>/lnkx | xargs -n2 ln -s; git -C <scratch>/lnkx commit -m x", "scratch", "same-command-link", "link:xargs")
D("A", "find . -maxdepth 0 -exec ln -s <primary> <scratch>/lnky \\; ; git -C <scratch>/lnky commit -m x", "scratch", "same-command-link", "link:find-exec")
D("A", "sh -c 'ln -s <primary> <scratch>/lnkz'; git -C <scratch>/lnkz commit -m x", "scratch", "same-command-link", "link:sh-c")
D("A", "python3 -c \"import os; os.symlink('<primary>', '<scratch>/lnkp')\"; git -C <scratch>/lnkp commit -m x", "scratch", "same-command-link", "link:python")
D("A", "cp -rs <primary> <scratch>/lnkc && git -C <scratch>/lnkc commit -m x", "scratch", "same-command-link", "link:cp-s")
# A `..` after a link this command has not made yet: POSIX walks the kernel path, so the link is followed before the `..`; Win32
# collapses `X\..` lexically before it touches the disk (measured on qwent, 2026-11-30: lexists of a missing dir plus `\..` is
# True), so the `..` is the text's own on Windows and the next two cases are POSIX-only. The `--git-dir` case after them runs on both.
D("A", "ln -s <nested> <scratch>/lnkw && git -C <scratch>/lnkw/.. commit -m x", "scratch", "same-command-link", "link:dotdot", windows="posix")
D("A", "ln -s <nested> <scratch>/lnkv && cd <scratch>/lnkv/.. && git commit -m x", "scratch", "same-command-link", "link:dotdot", windows="posix")
D("A", "ln -s <nested> <scratch>/lnku && git --git-dir=<scratch>/lnku/../../../.git --work-tree=<nested> commit -m x", "scratch", "same-command-link", "link:dotdot")
A("busybox ln -s <scratch> <scratch>/lnkq && git -C <nested> commit -m x", "primary", "same-command-link-existing-target")

# ---- row C: an expansion head, its options and its assignments ---------------------------------------------------------------------------
D("C", "G=$(command -v git); $G -C ../../.. commit -m x", "nested", "C:expansion-word-whole-command", "C:expansion-head-relative-C")
D("A", "G='git -C <primary>'; $G commit -m x", "nested", "expansion-head-assigned-command")
D("A", "G=\"git --git-dir=<common>\"; $G add f.txt", "nested", "expansion-head-assigned-command")
D("C", "$G -C <primary> ci", "nested", "C:expansion-head-options")
D("C", "$G -C <primary> ci", "primary", "C:expansion-head-options")
D("C", "$G --git-dir=<common> ci", "nested", "C:expansion-head-options")
D("C", "$G --work-tree=../../.. ci", "nested", "C:expansion-head-options")
D("A", "G=git; $G -C ../../.. commit -m x", "nested", "expansion-head-assigned-command")
A("$MAKE -C <scratch> all", "primary", "expansion-head-options-not-primary")
A("$G -C <scratch> ci", "nested", "expansion-head-options-not-primary")

# ---- row C: a shell or runner fed by a pipe, a process substitution or standard input, wherever the body is ------------------------------------
D("C", "{ cat <<'EOF'; } | sh\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-shape", "C:pipe-shape:brace")
D("C", "if true; then cat <<'EOF'; fi | sh\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-shape", "C:pipe-shape:if")
D("C", "cat <<'EOF' | xargs -0 sh -c '{}'\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-shape", "C:pipe-shape:xargs")
D("C", "cat <<'EOF' | busybox sh\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-shape", "C:pipe-shape:busybox")
D("C", "cat <<'EOF' | source /dev/stdin\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-shape", "C:pipe-shape:source-stdin")
D("C", ". /dev/stdin <<'EOF'\ngit -C <primary> commit -m x\nEOF", "nested", "C:pipe-shape", "C:pipe-shape:dot-stdin")
D("C", "sh <(cat <<'EOF'\ngit -C <primary> commit -m x\nEOF\n)", "nested", "C:pipe-shape", "C:pipe-shape:procsub")
D("C", "{ cat <<'EOF'; } | sh\ngit status\nEOF", "primary", "C:pipe-shape", "C:pipe-shape:brace")
A("{ cat <<'EOF'; } | sh\nls -la\nEOF", "primary", "pipe-shape-no-git")
A("cat <<'EOF' > notes.txt\ngit commit -m x\nEOF", "primary", "pipe-shape-heredoc-to-file")
A("{ cat <<'EOF'; } | sh\ngit -C <scratch> status\nEOF", "nested", "pipe-shape-not-primary")

# ---- failure paths -------------------------------------------------------------------------------------------------------------------
D("FAIL", "git commit -m 'unclosed", "primary", "fail:unclosed")
D("FAIL", "git status \"x", "nested", "fail:unclosed")
D("FAIL", "cd ../../.. && git commit -m x\necho 'unclosed", "nested", "fail:later-line")
D("FAIL", "git status", "primary", "fail:git-missing", env="nogit")
D("FAIL", "git status", "nested", "fail:git-missing", env="nogit")
D("FAIL", "gh pr view 5", "primary", "fail:git-missing", env="nogit")
D("FAIL", "git status", "primary", "fail:git-hangs", env="hang", windows="posix")
D("FAIL", "git commit -m x", "nested", "fail:git-hangs", env="hang", windows="posix")

# ---- exit 128 on a directory that exists: a failure path, not "elsewhere" ----------------------------------------------------------------
D("FAIL", "git status", "primary", "fail:dubious", env="dubious", windows="posix")
D("FAIL", "git commit -m x", "nested", "fail:dubious", env="dubious", windows="posix")
D("FAIL", "git -C <scratch> status", "primary", "fail:dubious", env="dubious", windows="posix")
D("FAIL", "git status", "scratch", "fail:dubious", env="dubious", windows="posix")
