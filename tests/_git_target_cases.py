# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one case table of the ``target`` mode of the subagent git guard (RDR-260, the seatbelt and row A only).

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
            "git fetch --refmap=x origin", "git fetch --upload-pack=x origin", "git fetch --recurse-submodules", "git fetch +refs/heads/x:refs/x",
            # a word the shell fills in at run time may be a refspec that writes a local ref, or several words
            "git fetch origin $B", "git fetch origin \"$(git rev-parse HEAD)\"", "git fetch \"$X\"", "git fetch origin `echo x:y`"):
    D("A", cmd, "primary", "A:fetch")
A("git fetch origin x", "primary", "A:fetch-literal")
for cmd in ("git worktree add <scratch>/x", "git worktree add -B nb <scratch>/x", "git worktree add -f --detach <scratch>/x",
            "git worktree add --force --detach <scratch>/x", "git worktree add --lock --detach <scratch>/x",
            "git worktree add --orphan <scratch>/x", "git worktree add --detach <primary>", "git worktree add $P --detach",
            "git worktree remove <sibling>", "git worktree prune"):
    D("A", cmd, "primary", "A:worktree")
# clone and init: what is written is the destination operand, not the directory git runs in
_URL = "https://example.invalid/o/r.git"
for cmd in (f"git clone {_URL} <scratch>/c1", f"git clone -q --depth 1 -b main --single-branch {_URL} <scratch>/c2",
            "git clone --bare <other> <scratch>/c3", "git init <scratch>/i1", "git init -q -b main <scratch>/i2",
            "git init --bare --initial-branch=main <scratch>/i3"):
    A(cmd, "primary", "new-repo:scratch-from-primary")
for cmd in (f"git clone {_URL}", f"git clone {_URL} sub", f"git clone {_URL} <primary>/sub", f"git clone {_URL} <nested>/sub",
            f"git clone {_URL} <holder>/sub", f"git clone {_URL} $D", f"git clone {_URL} \"$(mktemp -d <primary>/tXXXX)\"", f"git clone {_URL} \"$(mktemp -d tXXXX)\"", f"git clone {_URL} ~/c",
            f"git clone {_URL} <scratch>/a <scratch>/b", "git clone ext::sh <scratch>/c", "git clone -- ext::sh <scratch>/c",
            f"git clone --template=<scratch> {_URL} <scratch>/c", f"git clone -c core.fsmonitor=x {_URL} <scratch>/c",
            f"git clone --config core.fsmonitor=x {_URL} <scratch>/c", f"git clone -u prog {_URL} <scratch>/c",
            f"git clone --upload-pack=prog {_URL} <scratch>/c", f"git clone --separate-git-dir <scratch>/g {_URL} <scratch>/c",
            f"git clone --recurse-submodules {_URL} <scratch>/c", f"git clone --reference <primary> {_URL} <scratch>/c",
            "git init", "git init sub", "git init <primary>", "git init <primary>/sub", "git init <nested>", "git init $D",
            "git init --template=<scratch> <scratch>/i", "git init --separate-git-dir <scratch>/g <scratch>/i",
            "git init <scratch>/a <scratch>/b"):
    D("A", cmd, "primary", "new-repo:from-primary")
D("A", f"git clone {_URL} <link>/sub", "primary", "new-repo:from-primary", "symlink")
D("A", "git init <link>", "primary", "new-repo:from-primary", "symlink")
# run somewhere else, aimed at the primary: the destination, a git dir or a template the command names
for cmd in (f"git -C <scratch> clone {_URL} <primary>/sub", f"cd <scratch> && git clone {_URL} <primary>/sub",
            "git -C <scratch> init <primary>", "git -C <scratch> init --template=<scratch> <primary>",
            "git -C <scratch> init <primary>/sub", "git -C <scratch> init --separate-git-dir=<primary>/g x",
            "git -C <scratch> init --separate-git-dir <holder>/g x", f"git -C <scratch> clone --separate-git-dir=<common>/g {_URL} x",
            "git -C <scratch> init $D", f"git -C <scratch> clone {_URL} \"$(pwd)\"", "git -C <other> init <primary>/sub"):
    D("A", cmd, "primary", "new-repo:into-primary")
for cmd in ("git init <primary>/sub", f"git clone {_URL} <primary>/sub", "git init <holder>/sub"):
    D("A", cmd, "nested", "new-repo:into-primary")
D("A", "git init <primary>", "scratch", "new-repo:into-primary")
D("A", "git -C <scratch> init <link>", "primary", "new-repo:into-primary", "symlink")
for cmd in (f"git -C <scratch> clone {_URL} repo", f"cd <scratch> && git clone --depth 1 {_URL} repo", "git -C <scratch> init x",
            "git -C <scratch> init --template=<scratch>/t x", f"git -C <scratch> clone -c a.b=c {_URL}",
            'D=<scratch>/v && git -C <scratch> init "$D"'):
    A(cmd, "primary", "new-repo:elsewhere")
for _verb, _spec_ in sorted(T._NEW_REPO.items()):
    _tail = f"{_URL} <scratch>/f" if _verb == "clone" else "<scratch>/f"
    for _flag in sorted(_spec_.long):
        A(f"git {_verb} --{_flag}{'=1' if _flag in _spec_.valued else ''} {_tail}", "primary", f"new-repo:flag:{_verb}:{_flag}")
# a repository that is not the session's is no place for a new one either; a linked worktree is not
for cmd in (f"git clone {_URL} <other>/sub", "git init <other>/sub", "git init <other>", f"git clone {_URL} <sibling>/sub",
            f"git clone {_URL} <common>/x", f"git clone {_URL} <scratch>/c*", f"ln -s <primary> <scratch>/l && git clone {_URL} <scratch>/l/sub",
            f"git clone --shared <primary> <scratch>/c", f"git clone --dissociate {_URL} <scratch>/c"):
    D("A", cmd, "primary", "new-repo:from-primary")
# the clone source is read: naming the primary there, or a word the shell fills in, is not a write
for cmd in ("git -C <scratch> clone <primary> x", "git -C <scratch> clone --mirror <primary> x", "git -C <scratch> clone --no-hardlinks <primary> x",
            "URL=https://example.invalid/o/r.git && git -C <scratch> clone \"$URL\" x",
            "git clone <primary> <scratch>/self"):
    A(cmd, "primary", "new-repo:source-read")
D("A", "git -C <scratch> clone --mirror <other> <primary>/sub", "primary", "new-repo:into-primary")
D("A", f"git -C <scratch> clone {_URL} <primary>/sub --progress", "primary", "new-repo:into-primary")
A("git init <scratch>/n1", "nested", "new-repo:elsewhere")
# review round on 398f55c6ba: what sends the write somewhere the destination does not say
for cmd in ("GIT_DIR=<common> git init <scratch>/x", "git --git-dir=<common> init <scratch>/x", "export GIT_DIR=<common>; git init <scratch>/x",
            "env GIT_DIR=<common> git init <scratch>/x", f"GIT_INDEX_FILE=<common>/index git clone {_URL} <scratch>/x",
            f"GIT_OBJECT_DIRECTORY=<common>/objects git clone {_URL} <scratch>/x", "GIT_COMMON_DIR=<common> git init <scratch>/x",
            f"GIT_SSH_COMMAND=prog git clone {_URL} <scratch>/x", f"GIT_TEMPLATE_DIR=<scratch> git clone {_URL} <scratch>/x",
            f"git clone {{{_URL},--upload-pack=prog}} <scratch>/c", f'git clone $(echo "--upload-pack=prog {_URL}") <scratch>/c',
            f'X="{_URL} -u prog"; git clone $X <scratch>/c', f"git clone --depth 1 $U <scratch>/c", "git init-db <primary>/x"):
    D("A", cmd, "primary", "new-repo:from-primary", "new-repo:redirected")
for cmd in (f"git -C <scratch> clone {{{_URL},--separate-git-dir=<primary>/g}} <scratch>/c", 'git -C <scratch> clone --mirror "$URL" x',
            f'X="{_URL} -u prog"; git -C <scratch> clone $X c', "git -C <scratch> init --shared $D",
            'git -C <scratch> init --shared "$(echo x)"', "git -C <scratch> init-db <primary>/x",
            "git -C <scratch> -c alias.ini=init ini <primary>/x", f"GIT_OBJECT_DIRECTORY=<common>/objects git -C <scratch> clone {_URL} x",
            "GIT_COMMON_DIR=<common> git -C <scratch> init x", "git -C <nested> init", "git -C <nested> init --template=<scratch>",
            "git -C <scratch> init <nested>", f"git -C <scratch> clone -c core.worktree=<primary> {_URL} y", "git -C <scratch> init --template=<scratch> <sibling>"):
    D("A", cmd, "primary", "new-repo:into-primary", "new-repo:redirected")
for cmd in (f"git -C <scratch> clone --separate <primary>/g {_URL} <scratch>/c", f"git -C <scratch> clone --sep <primary>/g {_URL} <scratch>/c"):
    D("A", cmd, "primary", "new-repo:into-primary", "new-repo:redirected")
# --sep=<path> (the = form) and an abbreviated init flag name the same path as the full flag
for cmd in (f"git -C <scratch> clone --sep=<primary>/g {_URL} <scratch>/c", "git -C <scratch> init --sep=<primary>/g <scratch>/i",
            "git -C <scratch> init --separate=<primary>/g <scratch>/i", "git -C <scratch> init --sep <primary>/g <scratch>/i",
            "git -C <scratch> init --separate-git-dir=<primary>/g <scratch>/i"):
    D("A", cmd, "primary", "new-repo:into-primary", "new-repo:redirected")
# --template is judged by its value, in every spelling, as its abbreviation is
for cmd in (f"git -C <scratch> clone --template=<primary>/t {_URL} <scratch>/c", f"git -C <scratch> clone --template <primary>/t {_URL} <scratch>/c",
            f"git -C <scratch> clone --templ=<primary>/t {_URL} <scratch>/c", f"git -C <scratch> clone --templ <primary>/t {_URL} <scratch>/c",
            "git -C <scratch> init --template=<primary>/t <scratch>/i", "git -C <scratch> init --template <primary>/t <scratch>/i",
            "git -C <scratch> init --templ=<primary>/t <scratch>/i"):
    D("A", cmd, "primary", "new-repo:into-primary", "new-repo:redirected")
# a boolean clone or init flag the table does not allow in the primary is still a known flag outside it: it hides no path, and the
# source of a clone is only read. Its value, when it has one, is a pathspec or a permission, not a path git writes.
for flag in ("--recurse-submodules", "--recurse-submodules=<primary>", "--recursive", "--shared", "-s", "--dissociate", "--tags", "--no-tags",
             "--shallow-submodules", "--no-shallow-submodules", "--remote-submodules", "--no-remote-submodules", "--also-filter-submodules",
             "--checkout", "--hardlinks", "--reject-shallow", "--no-reject-shallow", "--no-quiet", "--ipv4", "--ipv6",
             "--no-template", "--object-format=sha1", "--object-format sha1", "--no-object-format"):
    A(f"git -C <scratch> clone {flag} <primary> <scratch>/x", "primary", "new-repo:source-read")
A("git -C <scratch> init --shared <scratch>/i", "primary", "new-repo:elsewhere")
A("git -C <scratch> init --shared=group <scratch>/i", "primary", "new-repo:elsewhere")
# the value of init's --shared is a permission: a word that happens to name the primary is not a path git writes
A("git -C <scratch> init --shared=<primary> <scratch>/i", "primary", "new-repo:elsewhere")
A("git -C <scratch> init --no-template <scratch>/i", "primary", "new-repo:elsewhere")
D("A", f"git -C <scratch> clone --shared {_URL} <primary>/c", "primary", "new-repo:into-primary")
D("A", f"git -C <scratch> clone --recurse-submodules {_URL} <primary>/c", "primary", "new-repo:into-primary")
D("A", "git -C <scratch> init --shared <primary>/i", "primary", "new-repo:into-primary")
# an alias for another verb, defined beside it, changes no verdict outside the primary
A("git -C <scratch> -c alias.st=status st <primary>", "primary", "new-repo:elsewhere")
A("git -C <scratch> -c alias.x=log log -- <primary>/README.md", "primary", "new-repo:elsewhere")
A("git -C <scratch> -c alias.a=b -c alias.b=status a <primary>", "primary", "new-repo:elsewhere")
A("git -C <scratch> -c 'alias.s=\"status\"' s <primary>", "primary", "new-repo:elsewhere")
A("git -C <scratch> -c 'alias.s=status -s' s <primary>", "primary", "new-repo:elsewhere")
# an alias that leads to clone or init is read to the end: through other aliases the command defines, through quotes, and a body that
# cannot be read denies. Each disjunct of the body test has a case that only it denies.
for cmd in ("git -C <scratch> -c alias.a=b -c alias.b=init a <primary>/x",  # a chain
            f"git -C <scratch> -c alias.a=b -c alias.b=c -c alias.c=clone a {_URL} <primary>/x",  # a longer chain
            "git -C <scratch> -c alias.b=init -c alias.a=b a <primary>/x",  # defined in the other order
            "git -C <scratch> -c alias.A=init a <primary>/x",  # git folds the case of an alias name
            "git -C <scratch> -c 'alias.i=\"init\"' i <primary>/x",  # a double-quoted body
            "git -C <scratch> -c \"alias.i='init'\" i <primary>/x",  # a single-quoted body
            "git -C <scratch> -c 'alias.i=\"init\" <scratch>/y' i <primary>/x",  # a quoted word, then more
            "git -C <scratch> -c 'alias.i=in\"it\"' i <primary>/x",  # quotes inside the word
            "git -C <scratch> -c alias.a=b -c alias.b=init -c alias.b=status a <primary>/x",  # git keeps the last, the check reads them all
            "git -C <scratch> -c alias.i= i <primary>/x",  # an empty body
            "git -C <scratch> -c 'alias.i=$X' i <primary>/x",  # a body the shell fills in
            "git -C <scratch> -c 'alias.i={init,x}' i <primary>/x",  # a brace in the body
            "git -C <scratch> -c 'alias.i=!git init' i <primary>/x",  # a shell alias
            "git -C <scratch> -c 'alias.i=--no-pager init' i <primary>/x",  # a body that leads with an option
            "git -C <scratch> -c 'alias.i=\\status' i <primary>/x",  # a backslash: not read, and not worth reading
            "git -C <scratch> -c alias.a=b -c alias.b=a -c alias.b=init a <primary>/x",  # a loop, and another way out of it
            "git -C <scratch> -c alias.a=b -c alias.b=c -c alias.c=d -c alias.d=e -c alias.e=f -c alias.f=g -c alias.g=h -c alias.h=i "
            "-c alias.i=j -c alias.j=k -c alias.k=status a <primary>/x"):  # deeper than the check follows: denied, read no further
    D("A", cmd, "primary", "new-repo:into-primary", "new-repo:redirected")
# a body with an unclosed quote is not one git can run; the check cannot read it and the rule's failure path denies
D("FAIL", "git -C <scratch> -c 'alias.i=\"init' i <primary>/x", "primary", "new-repo:redirected")
# a loop of aliases reaches no verb: git refuses it, the check ends, and the command is allowed
A("git -C <scratch> -c alias.a=b -c alias.b=a a <primary>/x", "primary", "new-repo:elsewhere")
# git folds the case of the alias key (section and variable) and of the name a command or a body runs: each fold is a spelling that denies
for cmd in ("git -C <scratch> -c ALIAS.i=init i <primary>/x", "git -C <scratch> -c alias.I=init i <primary>/x",
            "git -C <scratch> -c alias.i=init I <primary>/x", "git -C <scratch> -c alias.a=B -c alias.b=init a <primary>/x"):
    D("A", cmd, "primary", "new-repo:into-primary", "new-repo:redirected")
# the depth boundary: a chain of 8 aliases is read to its end, a chain of 9 is read as leading to clone or init
_CHAIN = " ".join(f"-c alias.{n}={m}" for n, m in zip("abcdefgh", "bcdefgh")) + " -c alias.h=status"
A(f"git -C <scratch> {_CHAIN} a <primary>/x", "primary", "new-repo:elsewhere")
D("A", f"git -C <scratch> {_CHAIN.replace('alias.h=status', 'alias.h=i -c alias.i=status')} a <primary>/x", "primary", "new-repo:into-primary", "new-repo:redirected")
# a brace in the path of worktree add stays as it was: allowed (the shell makes it two words, and git reads the second as a commit-ish)
A("git worktree add <scratch>/w{1,2} -b b", "primary", "A:worktree-brace")
D("A", "git init", "nested", "new-repo:into-primary", "new-repo:redirected")
D("A", "git init sub", "nested", "new-repo:into-primary", "new-repo:redirected")
for cmd in (f"git -C <link>/.. clone {_URL} <primary-name>/x", "git -C <link>/.. init <primary-name>"):
    D("A", cmd, "scratch", "new-repo:into-primary", "symlink")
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
# a command-running form from the primary is a verb or flag off the allowlist
for cmd in ("git rebase --exec x", "git bisect run x", "git submodule foreach x", "git difftool --extcmd=x", "git -c alias.x='!sh' x"):
    D("A", cmd, "primary", "A:exec-form")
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
D("A", "GIT_INDEX_FILE=<common>/index git add f.txt", "nested", "GIT_INDEX_FILE")
D("A", "export GIT_INDEX_FILE=<primary>/.git/index; git add f.txt", "nested", "GIT_INDEX_FILE")
D("A", "GIT_INDEX_FILE=<scratch>/../../nowhere/$X git add f.txt", "nested", "GIT_INDEX_FILE", "unresolvable")
A("GIT_INDEX_FILE=<scratch>/idx git add f.txt", "nested", "GIT_INDEX_FILE-away")
A("GIT_INDEX_FILE=.git-idx git add f.txt", "nested", "GIT_INDEX_FILE-away")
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
D("A", "env -C <primary> git commit -m x", "nested", "cd:env-C")
D("A", "git commit -m x && echo done", "primary", "cd:no-cd")
D("A", "cd <scratch> && echo hi; git commit -m x", "primary", "cd:;")
D("A", "git log --oneline | head -2; git add f.txt", "primary", "A:verb:add")
D("A", "git grep -n x; git commit --allow-empty -m x", "primary", "A:verb:commit")
# nexus-h0krx.4: a pipeline after `cd X &&` keeps the chain's fallback, the directory the command was started in (a failed cd leaves it there)
D("A", "cd <sibling> && ls | head; git add f.txt", "primary", "pipe-after-cd")
D("A", "cd <sibling> && ls | head\ngit add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:newline")
D("A", "cd <scratch>/no-such-dir && ls | head; git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:nonexistent")
D("A", "cd <sibling> && (ls | head); git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:subshell")
D("A", "cd <sibling> && ls; git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:no-pipe")
D("A", "cd <sibling> && ls 2>&1 | head -3; git commit -m x", "primary", "pipe-after-cd", "pipe-after-cd:stderr")
D("A", "cd <sibling> && ls | grep x | head; git stash list; git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:longer")
D("A", "cd <sibling> && true || ls | head; git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:or")
D("A", "cd <sibling> && ls |& head; git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:pipe-stderr")
A("cd <sibling> && ls | head && git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:chained")
A("cd <sibling> && ls | head && git add f.txt && git commit -m x", "primary", "pipe-after-cd", "pipe-after-cd:chained")
A("cd <sibling> && ls | head\ncd <sibling> && git add f.txt", "primary", "pipe-after-cd", "pipe-after-cd:re-cd")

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
    # nexus-h0krx.5: verbs that write nothing to the repository they run in
    "range-diff": "git range-diff HEAD~1..HEAD HEAD~1..HEAD", "diff-tree": "git diff-tree --no-commit-id --name-only -r HEAD",
    "hash-object": "git hash-object f.txt", "patch-id": "git patch-id --stable", "apply": "git apply --check p.diff",
    "merge-file": "git merge-file -p a.txt b.txt c.txt", "merge-tree": "git merge-tree HEAD HEAD HEAD", "reflog": "git reflog -5",
    "bundle": "git bundle verify <scratch>/b.bundle",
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

# nexus-h0krx.5: inert verbs, decided by what each writes. A verb that writes into the repository's objects, refs, index or config
# stays on the primary's deny side (hash-object -w, write-tree, stash create, merge-tree --write-tree, bundle unbundle, ...).
for cmd, verb in (
    ("git hash-object f.txt", "hash-object"), ("git hash-object --stdin", "hash-object"), ("git hash-object -t blob --no-filters f.txt", "hash-object"),
    ("git hash-object --stdin-paths", "hash-object"), ("git hash-object --path=x.py f.txt", "hash-object"),
    ("git range-diff HEAD~3..HEAD develop~3..develop", "range-diff"), ("git range-diff --no-color --creation-factor=60 a..b c..d", "range-diff"),
    ("git range-diff --left-only --stat a b c", "range-diff"),
    ("git diff-tree --no-commit-id --name-only -r HEAD", "diff-tree"), ("git diff-tree --cc --name-only -r HEAD", "diff-tree"),
    ("git diff-tree -p --root HEAD", "diff-tree"), ("git diff-tree --stdin --name-status", "diff-tree"),
    ("git apply --check p.diff", "apply"), ("git apply --stat p.diff", "apply"), ("git apply --numstat --summary p.diff", "apply"),
    ("git show HEAD | git apply --check -R", "apply"), ("git apply --check --index p.diff", "apply"), ("git apply --check --cached p.diff", "apply"),
    ("git apply --check --whitespace=fix -p1 p.diff", "apply"),
    ("git merge-file -p a.txt b.txt c.txt", "merge-file"), ("git merge-file <scratch>/a.txt <scratch>/b.txt <scratch>/c.txt", "merge-file"),
    ("git merge-file -L a -L b -L c <scratch>/a.txt <scratch>/b.txt <scratch>/c.txt", "merge-file"), ("git merge-file --stdout --diff3 -L a -L b -L c a.txt b.txt c.txt", "merge-file"),
    ("git merge-tree HEAD HEAD HEAD", "merge-tree"), ("git merge-tree --trivial-merge HEAD HEAD HEAD", "merge-tree"),
    ("git log -F --grep=a.b", "log"), ("git log -E --oneline --grep='a|b'", "log"), ("git -C <scratch> log -F --grep=x", "log"),
    ("git clone -h", "help"), ("git init -h", "help"), ("git commit -h", "help"), ("git stash --help", "help"), ("git push --help", "help"),
    ("git patch-id --stable", "patch-id"), ("git patch-id --verbatim", "patch-id"), ("git diff HEAD~1 | git patch-id", "patch-id"),
    ("git diff --no-index a.txt b.txt", "diff-no-index"), ("git diff --no-index --stat a.txt b.txt", "diff-no-index"),
    ("git reflog", "reflog"), ("git reflog -5 --date=iso", "reflog"), ("git reflog show HEAD", "reflog"), ("git reflog list", "reflog"),
    ("git reflog exists refs/heads/develop", "reflog"),
    ("git config --file <scratch>/c.cfg --list", "config-file"), ("git config -f <scratch>/c.cfg --get a.b", "config-file"),
    ("git bundle create <scratch>/b.bundle HEAD", "bundle"), ("git bundle create -q <scratch>/b.bundle origin/develop..HEAD", "bundle"),
    ("git bundle verify <scratch>/b.bundle", "bundle"), ("git bundle list-heads <scratch>/b.bundle", "bundle"), ("git bundle create - HEAD", "bundle"),
):
    A(cmd, "primary", "inert:" + verb)
for cmd, verb in (
    # what is written to the repository's objects, refs, index, config or tree
    ("git hash-object -w f.txt", "hash-object"), ("git hash-object --stdin -w", "hash-object"), ("git hash-object -tblob -w f.txt", "hash-object"),
    ("git hash-object --literally -w f.txt", "hash-object"), ("git hash-object --stdin-paths -w", "hash-object"),
    ("git apply p.diff", "apply"), ("git apply --index p.diff", "apply"), ("git apply --cached p.diff", "apply"), ("git apply --check --apply p.diff", "apply"),
    ("git apply --stat --apply p.diff", "apply"), ("git apply --reject p.diff", "apply"), ("git apply --3way --check p.diff", "apply"),
    ("git apply --check --output=x p.diff", "apply"),
    ("git merge-file a.txt b.txt c.txt", "merge-file"), ("git merge-file -q a.txt b.txt c.txt", "merge-file"),
    ("git merge-file <primary>/a.txt <scratch>/b.txt <scratch>/c.txt", "merge-file"), ("git merge-file -L x $MF b c", "merge-file"),
    ("git merge-file --object-id -p a b c", "merge-file"), ("git merge-file -p a.txt b.txt", "merge-file"),
    ("git merge-tree --write-tree a b", "merge-tree"), ("git merge-tree --write-tree --name-only a b", "merge-tree"), ("git merge-tree a b", "merge-tree"),
    ("git write-tree", "write-tree"), ("git write-tree --missing-ok", "write-tree"), ("git stash create", "stash-create"), ("git stash create wip", "stash-create"),
    ("git stash store abc", "stash-store"),
    ("git reflog drop --all", "reflog"), ("git reflog --expire=now", "reflog"), ("git reflog --stale-fix", "reflog"),
    ("git config --file <scratch>/c.cfg a.b c", "config-file"), ("git config --file <scratch>/c.cfg --unset a.b", "config-file"),
    ("git config --file <scratch>/c.cfg --add a.b c", "config-file"),
    ("git bundle create <primary>/b.bundle HEAD", "bundle"), ("git bundle create b.bundle HEAD", "bundle"),
    ("git bundle create $B HEAD", "bundle"), ("git bundle create <link>/b.bundle HEAD", "bundle"), ("git bundle create <scratch>/b.bundle HEAD --output=x", "bundle"),
    ("git bundle create", "bundle"), ("git bundle unbundle <scratch>/b.bundle", "bundle"), ("git bundle", "bundle"),
    ("git clone -h x", "help"), ("git commit -h -m x", "help"), ("git stash -h pop", "help"), ("git commit --help -m x", "help"),
    ("git diff --no-index --output=x a b", "diff-no-index"), ("git log --no-pager", "log"),
):
    D("A", cmd, "primary", "inert-deny:" + verb, *(("symlink",) if "<link>" in cmd else ()))
# a word the shell fills in could be the flag or the subcommand that writes: it is read as its literal value, and one with none denies
A("P=p.diff; git apply --check $P", "primary", "inert:apply")
A("P=p.diff; git apply --check \"$P\"", "primary", "inert:apply")
A("B=<scratch>/b.bundle; git bundle create \"$B\" HEAD", "primary", "inert:bundle")
A("F=f.txt; git hash-object $F", "primary", "inert:hash-object")
for cmd in ("git apply --check $P", "git apply --check $(ls *.diff)", "X=--apply; git apply --check $X p.diff", "X='--check --apply'; git apply $X p.diff",
            "git apply --check {a,b}.diff", "git hash-object ${X}", "X=-w; git hash-object $X f.txt", "git hash-object $(echo -w) f.txt",
            "git reflog ${x}expire --all", "x=expire; git reflog $x --all", "git reflog $R", "git merge-tree --write-tree $A $B",
            "git merge-file $P $Q $R", "git bundle ${S} <scratch>/b.bundle HEAD"):
    D("A", cmd, "primary", "inert-deny:filled-in")
D("S", "git reflog expire --all", "primary", "inert-deny:reflog")  # the seatbelt reads these two first
D("S", "git reflog delete HEAD@{1}", "primary", "inert-deny:reflog")
A("git bundle create <nested>/b.bundle HEAD", "primary", "inert:bundle")  # a file in a linked worktree is not the primary's tree
# the same inert verbs are no reason to let a failed cd through: the call after the `;` still counts the primary
for cmd in ("cd <sibling> && git hash-object f.txt; git add f.txt", "cd <sibling> && git apply --check p.diff; git apply p.diff",
            "cd <sibling> && git range-diff a b c d; git commit -m x"):
    D("A", cmd, "primary", "inert-cd-twin")
A("cd <sibling> && git hash-object f.txt && git apply --check p.diff && git add f.txt", "primary", "inert-cd-twin")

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
    ("echo 'unclosed", "primary", "fail-allowed"),
    ("ls -la && echo done", "primary", "no-git"),
    ("scripts/git-push-develop.sh abc123", "primary", "script-named-git"),
    ("make test", "primary", "no-git"),
):
    A(cmd, cwd, tag)

D("A", "git log --output=f", "primary", "W:not-from-primary")
D("A", f"git clone {_URL} \"$(mktemp -d)\"", "primary", "mktemp:withdrawn")

# ---- nexus-h0krx.6: what the resolver could not place before, and a failed-cd twin for every new allow --------------------------------------
# A loop body runs where its header ran: `cd X && for ...; do git ...; done` runs nothing when the cd fails, and the `;` before `do` is not a
# separator. A run of body commands with no change of directory keeps the directory it started in.
A("cd <sibling> && for f in a b; do git add \"$f\"; done", "primary", "loop:cd-and")
A("cd <sibling> && for f in a b; do git add \"$f\"; done && git commit -m x", "primary", "loop:cd-and")
A("cd <sibling> && for i in 1 2 3; do out=$(git rebase --continue 2>&1); echo \"$out\"; git add -u; done", "primary", "loop:cd-and")
A("cd <sibling> && for f in a b; do\n  git add \"$f\"\ndone", "primary", "loop:cd-and", "loop:newline")
A("cd <sibling> && while read f; do git add \"$f\"; done < list.txt", "primary", "loop:cd-and", "loop:while")
A("cd <sibling> && until git add f.txt; do sleep 1; done", "primary", "loop:cd-and", "loop:while")
A("cd <sibling> || exit 1; for f in a b; do git add \"$f\"; done; git commit -m x", "primary", "loop:cd-exit")
A("cd <sibling> || exit 1\nfor f in a b; do git add \"$f\"; done\ngit commit -m x", "primary", "loop:cd-exit")
A("cd <scratch>; for f in a b; do git -C <nested> add \"$f\"; done", "primary", "loop:abs-C")
A("cd <scratch>; for f in a b; do git add \"$f\"; done", "nested", "loop:earlier-cd")  # the shell is in the scratch directory or the worktree it started in
A("cd <sibling>; for f in a b; do git add \"$f\"; done", "nested", "loop:earlier-cd")
A("for f in a b; do git add \"$f\"; done; for g in c d; do git add \"$g\"; done", "nested", "loop:two")
D("A", "cd <sibling>; for f in a b; do git add \"$f\"; done", "primary", "loop:cd-semicolon")
D("A", "cd <sibling> && true; for f in a b; do git add \"$f\"; done", "primary", "loop:cd-semicolon")
D("A", "cd <sibling> || true; for f in a b; do git add \"$f\"; done", "primary", "loop:cd-semicolon")
D("A", "cd <scratch>/no-such-dir; for f in a b; do git add \"$f\"; done", "primary", "loop:cd-semicolon")
D("A", "cd <sibling> && for f in a b; do git add \"$f\"; done; git commit -m x", "primary", "loop:after-done")
D("A", "cd <sibling> && for f in a b; do git add \"$f\"; done\ngit commit -m x", "primary", "loop:after-done")
D("A", "cd <scratch>/no-such-dir && for f in a b; do echo \"$f\"; done; git add f.txt", "primary", "loop:after-done")
D("A", "cd <sibling> && while read f; do echo \"$f\"; done < list.txt; git add f.txt", "primary", "loop:after-done")
D("A", "cd <sibling> && for f in a b; do cd <primary>; git add \"$f\"; done", "primary", "loop:cd-inside")
D("A", "cd <sibling> && for f in a b; do cd \"$f\"; git add g.txt; done", "primary", "loop:cd-inside")
D("A", "cd <sibling> && for f in a b; do git -C \"$f\" add g.txt; done", "primary", "loop:cd-inside")
D("A", "cd <primary>; for f in a b; do git add \"$f\"; done", "nested", "loop:earlier-cd")
D("A", "cd <sibling> && while cd <primary>; do git add f.txt; break; done", "primary", "loop:cd-inside")
D("A", "for f in a b; do git add \"$f\"; done", "primary", "loop:no-cd")
# a loop that opens behind `{`, `then` or `do` is a loop all the same
_NEST = 'for i in 1 2; do u=$(git diff --name-only); [ -z "$u" ] && { git rebase --continue; } || { for f in $u; do git add "$f"; done; git rebase --continue; }; done'
A("cd <sibling> && " + _NEST, "primary", "loop:nested")
A("cd <sibling> && for i in 1 2; do if true; then for f in a b; do git add \"$f\"; done; fi; git commit -m x; done", "primary", "loop:nested")
D("A", "cd <sibling>; " + _NEST, "primary", "loop:nested")
D("A", "cd <sibling> && " + _NEST + "; git commit -m x", "primary", "loop:nested")
D("A", "cd <sibling> && for i in 1 2; do if true; then for f in a b; do cd <primary>; git add \"$f\"; done; fi; done", "primary", "loop:nested")
# a function body runs wherever the shell is when it is called: with no change of directory in it, that is every directory the text reaches
A("cd <sibling> && true; f() { git add f.txt; }; f", "nested", "function:linked-worktree-cwd")
A("cd <sibling> && git add f.txt && git commit -q -F - <<'EOF'\nmsg\nEOF\nrun() { echo x; }\ngit add g.txt", "nested", "function:linked-worktree-cwd")
A("run() { ls; }; cd <sibling> && git add f.txt && run", "nested", "function:linked-worktree-cwd")
D("A", "cd <sibling> && git add f.txt && git commit -q -F - <<'EOF'\nmsg\nEOF\nrun() { echo x; }\ngit add g.txt", "primary", "function:cd-fallback")
D("A", "cd <sibling> && f() { git add f.txt; }; f", "primary", "function:cd-fallback")
D("A", "cd <sibling> && true; f() { git add f.txt; }; f", "primary", "function:cd-fallback")
D("A", "cd <sibling> && f() { cd <primary>; git commit -m x; }; f", "primary", "function:cd-inside")
D("A", "f() { git add f.txt; }; cd <primary>; f", "nested", "function:cd-fallback")
D("A", "f() { git add f.txt; }; cd <primary> && f", "nested", "function:cd-fallback")
# `$PWD` is the directory the command runs in when there is only one
A("cd <nested> && W=$PWD && git -C \"$W\" add f.txt", "primary", "PWD")
A("cd <nested> && git -C \"$PWD\" add f.txt", "primary", "PWD")
A("cd <sibling> && W=${PWD} && git -C $W add f.txt && git -C $W commit -m x", "primary", "PWD")
A("cd <nested> && W=$PWD && cd <sibling> && git -C \"$W\" commit -m x", "primary", "PWD")
A("cd <nested> && git add f.txt && W=$PWD && git -C $W commit -m x", "primary", "PWD")
D("A", "cd <nested>; W=$PWD; git -C \"$W\" add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> || true; git -C \"$PWD\" add f.txt", "primary", "PWD:twin")
D("A", "cd <scratch>/no-such-dir; W=$PWD; git -C \"$W\" add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && true; W=$PWD; git -C \"$W\" add f.txt", "primary", "PWD:twin")
D("A", "W=$PWD; git -C \"$W\" add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && git -C \"$PWD/../../..\" add f.txt", "primary", "PWD:twin")
D("A", "export PWD=<primary>; cd <nested> && git -C \"$PWD\" add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && W=$PWD/../../.. && git -C \"$W\" add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && W=$PWD && cd <primary> && git add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && W=$PWD; git -C \"$W\" add f.txt", "primary", "PWD:twin")  # a failed cd leaves W unset, and `git -C \"\"` stays where it is
D("A", "cd <nested> && W=$PWD\ngit -C \"$W\" add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && W=$PWD; cd \"$W\" && git add f.txt", "primary", "PWD:twin")
D("A", "cd <nested> && W=<nested>; git -C \"$W\" add f.txt", "primary", "var:conditional")
D("A", "cd <nested> && export W=<nested>; git -C \"$W\" add f.txt", "primary", "var:conditional")
D("A", "cd <nested> || W=<nested>; git -C \"$W\" add f.txt", "primary", "var:conditional")
A("cd <nested> && W=<nested> && git -C \"$W\" add f.txt", "primary", "var:conditional")
A("W=<nested> && git -C \"$W\" add f.txt; git -C \"$W\" commit -m x", "primary", "var:conditional")
A("cd <nested> && W=$PWD && git -C \"$W\" add f.txt && git -C \"$W\" commit -m x", "primary", "PWD")
# a name set at the end of a chain is its value or nothing after it: files and revisions are left out when it is nothing, a path or a flag is not
A("cd <nested> && P=p.diff; git apply --check $P", "primary", "var:conditional")
A(f"cd <sibling> && S=<scratch>/s-$$; mkdir -p $S && git clone {_URL} $S/r", "nested", "var:conditional")  # `$S/r` is `/r` when the cd failed: outside every repository
D("A", f"cd <sibling> && S=<scratch>/s-$$; git clone {_URL} $S", "nested", "var:conditional")  # `$S` alone is nothing when the cd failed: the clone lands in the directory git runs in
D("A", f"cd <sibling> && S=<scratch>/s-$$; git clone {_URL} $S/<primary>/r", "nested", "var:conditional")
D("A", f"cd <sibling> && S=<primary>; git clone {_URL} $S/r", "nested", "var:conditional")
# `$S/<primary>/r` is `/<primary>/r` when the cd failed: on Windows `/C:/.../primary/r`, which Windows resolves as `C:/.../primary/r` (nexus-h0krx.6)
D("A", "cd <sibling> && S=<scratch>/s-$$; git -C $S/<primary> commit -m x", "nested", "var:conditional")
D("A", f"cd <sibling> && S=<scratch>/s-$$; git clone {_URL} $S/<primary-fwd>/r", "nested", "var:conditional", windows="windows")
D("A", f"cd <sibling> && S=x; git clone {_URL} $S", "nested", "var:conditional")
A("cd <nested> && F=f.txt; git hash-object $F", "primary", "var:conditional")
D("A", "cd <nested> && X=--apply; git apply --check $X p.diff", "primary", "var:conditional")
D("A", "cd <nested> && X=-w; git hash-object $X f.txt", "primary", "var:conditional")
D("A", "cd <nested> && B=<scratch>/b.bundle; git bundle create $B HEAD", "primary", "var:conditional")
D("A", "cd <nested> && X=expire; git reflog $X --all", "primary", "var:conditional")
# a name made by `mktemp -d` is its value or empty (a failed mktemp, or a TMPDIR the guard cannot see), so it is never a place: withdrawn in the
# fix round of nexus-h0krx.4. A process id in a path is digits and is placed by what is around it.
D("A", "T=$(mktemp -d) && cd $T && git init -q r && git -C r commit --allow-empty -m x", "primary", "mktemp:withdrawn")
D("A", "cd $(mktemp -d) && git init -q r && cd r && git commit --allow-empty -m x", "primary", "mktemp:withdrawn")
D("A", "T=$(mktemp -d <scratch>/tXXXX) && cd $T && git init -q . && git add f.txt", "primary", "mktemp:withdrawn")
D("A", "T=$(mktemp -d -t probe.XXXX) && mkdir $T/r && cd $T/r && git init -q . && git add f.txt", "primary", "mktemp:withdrawn")
A("B=<scratch>/probe-$$; mkdir -p $B/primary && cd $B/primary && git init -q -b develop . && git add f.txt", "primary", "pid")
D("A", "cd <nested> && T=$(mktemp -d) && git -C $T init -q && git -C $T add f.txt", "primary", "mktemp:withdrawn")
D("A", "T=$(mktemp -d); cd <primary>/.claude; git add f.txt", "nested", "mktemp:twin")
D("A", "T=$(mktemp -d) && cd $T; git add f.txt", "primary", "mktemp:twin")
D("A", "cd $(mktemp -d); git add f.txt", "primary", "mktemp:twin")
D("A", "cd $(mktemp -d <primary>/tXXXX) && git add f.txt", "nested", "mktemp:twin")
D("A", "cd $(mktemp -d tXXXX) && git add f.txt", "primary", "mktemp:twin")
D("A", "cd $(mktemp -d $X) && git add f.txt", "primary", "mktemp:twin")
D("A", "cd $(mktemp -d -p <primary>) && git add f.txt", "nested", "mktemp:twin")
D("A", "cd $(mktemp) && git add f.txt", "primary", "mktemp:twin")
D("A", "T=$(mktemp -d); cd $T/r || exit 1; git add f.txt", "primary", "mktemp:withdrawn")  # an empty $T makes `cd /r` fail, but the name is not a place the guard can read
D("A", "T=$(mktemp -d <primary>/tXXXX) && git -C $T init -q && git add f.txt", "primary", "mktemp:twin")
D("A", "B=<primary>/probe-$$; mkdir -p $B && cd $B && git add f.txt", "nested", "pid:twin")
D("A", "B=<primary>/probe-$$; cd $B; git add f.txt", "primary", "pid:twin")
D("A", "cd <scratch>/probe-$$; git add f.txt", "primary", "pid:twin")
D("A", "git -C <primary>/probe-$$ add f.txt", "nested", "pid:twin")
# a commit's author and committer words say who, not where: a new repository that sets them writes only its destination
A("GIT_AUTHOR_NAME=a GIT_AUTHOR_EMAIL=a@b git init -q <scratch>/ident", "primary", "new-repo:identity")
A("export GIT_COMMITTER_NAME=a GIT_COMMITTER_EMAIL=a@b GIT_AUTHOR_DATE=2026-01-01; git init -q <scratch>/ident2", "primary", "new-repo:identity")
A("GIT_COMMITTER_DATE=x git clone -q https://example.invalid/o/r.git <scratch>/ident3", "primary", "new-repo:identity")
D("A", "GIT_AUTHOR_NAME=a GIT_DIR=<common> git init -q <scratch>/ident", "primary", "new-repo:identity")
D("A", "GIT_AUTHOR_NAME=a git init -q <primary>/ident", "primary", "new-repo:identity")
D("A", "GIT_AUTHOR_NAME=a GIT_TEMPLATE_DIR=<scratch> git init -q <scratch>/ident", "primary", "new-repo:identity")

# ---- fix round 2 (nexus-h0krx.4 to .7): every row denies from the primary and from a linked worktree ---------------------------------
def DB(cmd: str, *tags: str) -> None:
    for cwd in ("primary", "nested"):
        D("A", cmd, cwd, "fix2", *tags)


# B1/B2: a name `mktemp -d` makes is its value or empty; TMPDIR set in the command moves the directory it makes
for _c in ('D=$(mktemp -d); cd "$D" && git commit -qm x', 'D=$(mktemp -d); git -C "$D" commit -qm x', 'git -C "$(mktemp -d)" commit -qm x',
           'cd "$(mktemp -d)" && git commit -qm x', 'T=$(mktemp -d) && cd "$T" && git init -q && git commit -qm x',
           'D=$(mktemp -d) && (cd $D && git add f && git commit -qm t)', 'D=$(mktemp -d); cd $D && git add f',
           'H=$(mktemp -d); cd $H/proj && git init -q . && git add f',
           "export TMPDIR=<primary>/.tmp && cd $(mktemp -d) && git add f", "TMPDIR=<primary>/sub; D=$(mktemp -d); cd $D && git commit -qm x",
           "TMPDIR=$P; export TMPDIR; D=$(mktemp -d) && git -C $D commit -qm x"):
    DB(_c, "mktemp:twin")
# B3: a name set where it may not run is unset or old afterwards
for _c in ('cd <sibling> && W=$PWD || git -C "$W" add f', 'cd <sibling> && if true; then W=$PWD; fi; git -C "$W" add f',
           'cd <sibling> && for d in a b; do W=$PWD; done; git -C "$W" add f', 'cd <sibling> && while true; do W=$PWD; break; done; git -C "$W" add f',
           'if cd <sibling>; then W=$PWD; fi; git -C "$W" add f', 'for d in $EMPTY; do W=<sibling>; done; git -C "$W" add f',
           'echo | W=$PWD; git -C "$W" add f', 'cd <sibling> && case x in x) W=$PWD;; esac; git -C "$W" add f',
           'cd <sibling> && f() { W=$PWD; }; f; git -C "$W" add f', 'cd <sibling> && { W=$PWD; }; git -C "$W" add f',
           'cd <sibling> && (W=$PWD); git -C "$W" add f', 'W=<sibling>; for d in a; do git -C "$W" add f; W=<primary>; done',
           'true || W=<sibling> && git -C "$W" add f', 'W=<sibling> & git -C "$W" add f',
           'W=<primary>; f() { git -C "$W" add f; }; W=<sibling>; f'):
    DB(_c, "var:unset")
# P1 negated cd, P2 a backgrounded list, P3 the last stage of a pipeline
for _c in ("if ! cd <sibling>; then git add f; fi", "! cd <sibling> && git add f", "! cd <sibling> || git add f; git commit -qm x"):
    D("A", _c, "primary", "fix2", "negated-cd")
    A(_c, "nested", "fix2", "negated-cd")  # from a linked worktree a cd that fails leaves git in a linked worktree: nothing reaches the primary
for _c in ("cd <sibling> && sleep 1 & git add f", "cd <sibling> && true & git add f", "(cd <sibling> && sleep 1) & git commit -qm x",
           "cd <sibling> && sleep 1 &\ngit add f"):
    D("A", _c, "primary", "fix2", "background")
    A(_c, "nested", "fix2", "background")  # as above: the shell stays in the linked worktree it started in
for _c in ("cd <sibling> && ls | cd <primary> && git add f", "cd <sibling> && ls | cd <primary>; git add f"):
    DB(_c, "pipe-last-stage")
# P4: a name rewritten without `=`
for _how in ("read W <<< <primary>", "printf -v W %s <primary>", "eval W=<primary>", "mapfile -t W <<< <primary>", "readarray W <<< <primary>",
             "getopts a W", "let W=1", "unset W", "for W in <primary>; do :; done", "select W in <primary>; do break; done",
             "declare -n W=X", "source ./env.sh", ". ./env.sh", 'read -r "$N"'):
    DB("W=<sibling> && " + _how + '; git -C "$W" add f', "var:rewrite")
    DB("W=<sibling>; " + _how + '; git -C "$W" add f', "var:rewrite")
# `W+=x` appends to W: its value is not x
for _c in ('W=<nested>; W+=/..; git -C "$W" add f', 'W=<nested> && W+=/.. && git -C "$W" add f', 'W=<nested>/..; W+=/.; git -C "$W" add f'):
    DB(_c, "var:append")
# P5: a directory change hidden in a body
for _c in ("cd <sibling> && for d in <primary>; do $CD $d; git add f; done", "cd <sibling> && for d in <primary>; do eval cd $d; git add f; done",
           "cd <sibling> && for d in <primary>; do source ./cd.sh; git add f; done", "cd <sibling> && for d in <primary>; do . ./cd.sh; git add f; done",
           "cd <sibling> && for d in <primary>; do c=cd; $c $d; git add f; done", "cd <sibling> && for d in <primary>; do command cd $d; git add f; done",
           "cd <sibling> && while read d; do builtin cd $d; git add f; done < dirs", "cd <sibling> && f() { $CD <primary>; git add f; }; f"):
    DB(_c, "body:hidden-cd")
# P6: a function called from a `$( )` at another directory
for _c in ("f() { git add f; }; x=$(cd <primary> && f)", "f() { git add f; }; cd <sibling> && x=$(cd <primary> && f)",
           "f() { git add f; }; x=$(cd <primary>; f)"):
    DB(_c, "function:subst")

# ---- the seatbelt (row S): what it denies today, from the payload cwd; target mode never lets through what it denies -----------------
# The nested worktree is dirty (a changed file and an untracked file) so the state rows fire.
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
    D("S", cmd, "nested", "S:" + tag)
D("S", "git push --force origin x", "scratch", "S:any-cwd")
D("S", "git -C <other> branch -D x", "primary", "S:other-repo")
A("git reset --hard", "sibling", "S:clean-worktree")
A("git checkout -- f.txt", "sibling", "S:clean-worktree")
D("A", "git config user.name x", "holder", "A:verb:config")

D("A", "git -C <common>/hooks commit -m x", "nested", "inside-common")
D("A", "git -C <common>/worktrees/one add f.txt", "nested", "inside-common")
D("A", "cd <common> && git commit -m x", "nested", "inside-common")
A("git -C <common>/hooks status", "nested", "inside-common-read-is-primary-read")
A("git -C <common> log --oneline -1", "nested", "inside-common-read-is-primary-read")

# ---- the routing-allow escape ---------------------------------------------------------------------------------------------------
# No row takes it under target (Sam's ruling, 2026-11-30, T2 ``nexus/sam-ruling-rdr260-escape-and-windows-ceiling-2026-11-30``):
# the seatbelt has no escape and target is a deny-superset of it, and the ruling extends that to row A and the failure path.
# A case tagged ``escape-ruled`` is a row A command with the comment on it; ``escape-never`` is a seatbelt or failure one.
_ESC = "  # routing-allow: the user asked for exactly this command"


def ESC(row: str, cmd: str, cwd: str) -> None:
    D(row, cmd + _ESC, cwd, "escape-ruled", "escape:" + row)


D("S", "git push --force origin x" + _ESC, "nested", "escape:S", "escape-never")
D("S", "git reset --hard" + _ESC, "nested", "escape:S", "escape-never")
D("S", "git branch -D feature/two" + _ESC, "primary", "escape:S", "escape-never")
D("S", "git " + "config --global user.name x" + _ESC, "nested", "escape:S", "escape-never")
D("FAIL", "git commit -m 'unclosed" + _ESC, "primary", "escape:FAIL", "escape-never")
ESC("A", "git commit -m x", "primary")
ESC("A", "git -C <primary> add f.txt", "nested")
ESC("A", "cd <primary> && git commit -m x", "nested")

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

# ---- HOME assigned anywhere in the text ----------------------------------------------------------------------------------------------
D("A", "HOME=<primary> cd; git commit -m x", "nested", "HOME", "HOME:prefix")
D("A", "HOME=<primary> cd && git commit -m x", "nested", "HOME", "HOME:prefix")

# ---- a link made anywhere in the text ----------------------------------------------------------------------------------------------------
D("A", "busybox ln -s <primary> <scratch>/lnkb && git -C <scratch>/lnkb commit -m x", "scratch", "same-command-link", "link:busybox")
D("A", "printf '%s\\n' <primary> <scratch>/lnkx | xargs -n2 ln -s; git -C <scratch>/lnkx commit -m x", "scratch", "same-command-link", "link:xargs")
D("A", "find . -maxdepth 0 -exec ln -s <primary> <scratch>/lnky \\; ; git -C <scratch>/lnky commit -m x", "scratch", "same-command-link", "link:find-exec")
D("A", "sh -c 'ln -s <primary> <scratch>/lnkz'; git -C <scratch>/lnkz commit -m x", "scratch", "same-command-link", "link:sh-c")
D("A", "python3 -c \"import os; os.symlink('<primary>', '<scratch>/lnkp')\"; git -C <scratch>/lnkp commit -m x", "scratch", "same-command-link", "link:python")
D("A", "cp -rs <primary> <scratch>/lnkc && git -C <scratch>/lnkc commit -m x", "scratch", "same-command-link", "link:cp-s")
# A `..` after a link this command has not made yet: POSIX walks the kernel path, so the link is followed before the `..`; Win32
# collapses `X\..` lexically before it touches the disk (measured on qwent with Python, 2026-11-30: lexists of a missing dir plus `\..`
# is True). The rule does not depend on which: a path whose part before its first `..` is missing cannot be placed, so it is the primary
# on both systems (`raw_path_exists`). Git itself on Windows (measured on qwent, 2026-11-30, git 2.54.0.windows.1, a real symlink):
# `git -C <link>\.. rev-parse --show-toplevel` collapses the `..` lexically too (it reports the link's parent, not the link target's),
# so the Windows reading is the text's own; the rule denies these cases anyway, because the link is made by the same command.
D("A", "ln -s <nested> <scratch>/lnkw && git -C <scratch>/lnkw/.. commit -m x", "scratch", "same-command-link", "link:dotdot")
D("A", "ln -s <nested> <scratch>/lnkv && cd <scratch>/lnkv/.. && git commit -m x", "scratch", "same-command-link", "link:dotdot")
D("A", "ln -s <nested> <scratch>/lnku && git --git-dir=<scratch>/lnku/../../../.git --work-tree=<nested> commit -m x", "scratch", "same-command-link", "link:dotdot")
A("busybox ln -s <scratch> <scratch>/lnkq && git -C <nested> commit -m x", "primary", "same-command-link-existing-target")

# ---- an expansion head that resolves to git, its options and its assignments ---------------------------------------------------------
D("A", "G='git -C <primary>'; $G commit -m x", "nested", "expansion-head-assigned-command")
D("A", "G=\"git --git-dir=<common>\"; $G add f.txt", "nested", "expansion-head-assigned-command")
D("A", "G=git; $G -C ../../.. commit -m x", "nested", "expansion-head-assigned-command")

# ---- failure paths -------------------------------------------------------------------------------------------------------------------
D("FAIL", "git commit -m 'unclosed", "primary", "fail:unclosed")
D("FAIL", "git status \"x", "nested", "fail:unclosed")
D("FAIL", "cd ../../.. && git commit -m x\necho 'unclosed", "nested", "fail:later-line")
D("FAIL", "git status", "primary", "fail:git-missing", env="nogit")
D("FAIL", "git status", "nested", "fail:git-missing", env="nogit")
D("FAIL", "git status", "primary", "fail:git-hangs", env="hang", windows="posix")
D("FAIL", "git commit -m x", "nested", "fail:git-hangs", env="hang", windows="posix")

# ---- exit 128 on a directory that exists: a failure path, not "elsewhere" ----------------------------------------------------------------
D("FAIL", "git status", "primary", "fail:dubious", env="dubious", windows="posix")
D("FAIL", "git commit -m x", "nested", "fail:dubious", env="dubious", windows="posix")
D("FAIL", "git -C <scratch> status", "primary", "fail:dubious", env="dubious", windows="posix")
D("FAIL", "git status", "scratch", "fail:dubious", env="dubious", windows="posix")


# ---- fix round 3 (nexus-h0krx.4 C1 to C4, .9 to .13): each row denies from the primary, the nested worktree and the sibling worktree ----
def D3(cmd: str, *tags: str) -> None:
    for cwd in ("primary", "nested", "sibling"):
        D("A", cmd, cwd, "fix3", *tags)


# C1: a joined `-v` (printf -vW) rewrites the name, and so does `builtin printf`
for _c in ('cd <sibling> && printf -vPWD %s <primary> && git -C $PWD add f', 'W=<sibling>; printf -vW %s <primary>; git -C "$W" add f',
           'W=<sibling>; builtin printf -vW %s <primary>; git -C "$W" add f', 'W=<sibling>; printf -v W %s <primary>; git -C "$W" add f',
           'W=<sibling>; command printf -vW %s <primary>; git -C "$W" add f', 'W=<sibling> && printf -vW %s <primary> && git -C "$W" add f'):
    D3(_c, "var:printf-v")
# C2: `((...))` runs in the current shell
for _c in ('W=<sibling> && ((W=1)) && git -C "$W" add f', 'W=<sibling>; ((W=1)) || true; git -C "$W" add f',
           'W=<sibling>; if ((W=1)); then git -C "$W" add f; fi', 'W=<sibling>; (( W = 1 )); git -C "$W" add f',
           'W=<sibling>; ((W+=1)); git -C "$W" add f', 'cd <sibling> && ((PWD=1)) && git -C $PWD add f', 'W=<sibling>; for ((W=0; W<1; W++)); do :; done; git -C "$W" add f'):
    D3(_c, "var:arith")
# C3: merge-file reads -p and --stdout from the parsed flags: `-L -p` is a label, and the first file is written
for _c in ("git -C <primary> merge-file -L -p f b c", "git -C <primary> merge-file -L -p .git/HEAD b c", "git -C <primary> merge-file -L x -L -p f b c",
           "git -C <primary> merge-file --diff-algorithm -p f b c", "git -C <primary> merge-file --marker-size -p f b c"):
    D3(_c, "inert:flag-value")
for _c in ("git merge-file -L -p f b c", "git merge-file -L -p .git/HEAD b c", "git merge-file --diff-algorithm --stdout f b c"):
    D("A", _c, "primary", "fix3", "inert:flag-value")
A("git -C <primary> merge-file -p f b c", "nested", "fix3", "inert:flag-value")
A("git merge-file -L x -p f b c", "primary", "fix3", "inert:flag-value")
# C4: apply reads --check and the others from the parsed flags, and stops at `--`
for _c in ("git -C <primary> apply --exclude --check p.patch", "git -C <primary> apply -- p.patch --check", "git -C <primary> apply --directory --check p.patch",
           "git -C <primary> apply --include --stat p.patch", "git -C <primary> apply --whitespace --summary p.patch", "git -C <primary> apply -p --check p.patch"):
    D3(_c, "inert:flag-value")
for _c in ("git apply --exclude --check p.patch", "git apply -- p.patch --check", "git apply --directory --check p.patch"):
    D("A", _c, "primary", "fix3", "inert:flag-value")
A("git apply --check -- p.patch", "primary", "fix3", "inert:flag-value")
A("git apply --exclude x --check p.patch", "primary", "fix3", "inert:flag-value")
# the same raw-word pattern in the other checks: a valued flag's argument is not a flag, and the stash subcommand is the first word
for _c in ("git config --file --list user.name x", "git config -f --list user.name x", "git config --default --get user.name x",
           "git config --type --list user.name x", "git branch --sort -a newb", "git branch --format -l newb", "git tag --sort -l v1",
           "git stash -m list", "git stash --keep-index list", "git stash -- list"):
    D("A", _c, "primary", "fix3", "inert:flag-value")
A("git config --file f --list", "primary", "fix3", "inert:flag-value")
A("git config --default x --get user.name", "primary", "fix3", "inert:flag-value")
A("git branch --sort -committerdate -a", "primary", "fix3", "inert:flag-value")
A("git tag --sort -v:refname -l", "primary", "fix3", "inert:flag-value")

# .9 (S1): a name rewritten where the scan did not look makes the name unknown
for _c in ('W=<sibling>; W[0]=<primary>; git -C "$W" add f', 'W=<sibling>; W[1]=x; git -C "$W" add f', 'W=<sibling>; W+=(x); git -C "$W" add f',
           'W=<sibling>; W=(<primary>); git -C "$W" add f', 'W=<sibling>; declare -a W; git -C "$W" add f', 'W=<sibling>; declare -A W; git -C "$W" add f',
           'W=<sibling>; echo $((W=1)); git -C "$W" add f', 'W=<sibling> && echo $((W=1)) && git -C "$W" add f',
           'W=<sibling>; x=$((W=1)); git -C "$W" add f', 'W=<sibling>; : $((W+=1)); git -C "$W" add f', 'W=<sibling>; echo "$((W=1))"; git -C "$W" add f',
           'W=<sibling>; echo $(( W = 1 )); git -C "$W" add f', 'cd <sibling> && echo $((PWD=1)) && git -C $PWD add f',
           'W=<sibling>; W=<primary> eval "git add f"; git -C "$W" add f', 'W=<sibling>; X=1 eval "W=<primary>"; git -C "$W" add f',
           'W=<sibling>; env W=<primary> sh -c "true"; git -C "$W" add f', 'W=<sibling>; W=<primary> sh -c "true"; git -C "$W" add f',
           'W=<sibling>; exec {W}>f; git -C "$W" add f', 'W=<sibling>; exec {W}<f; git -C "$W" add f',
           'W=<sibling>; coproc W { :; }; git -C "$W" add f', 'W=<sibling>; coproc W { cd <primary>; }; git -C "$W" add f',
           'W=<sibling>; coproc W (true); git -C "$W" add f'):
    D3(_c, "var:rewrite")
# .10 (S2): a function or alias that changes directory, a redefined cd, an alias that holds git
for _c in ("f() { cd <primary>; }; cd <sibling> && f && git add f", "f() { cd <primary>; }; cd <sibling> && f; git add f", "f() { cd <primary>; }; f; git add f",
           "function f { cd <primary>; }; cd <sibling> && f && git add f", "function f() { cd <primary>; }; cd <sibling> && f && git add f",
           "f() { cd <primary>; }; g() { f; }; cd <sibling> && g && git add f", "cd <sibling> && f() { cd <primary>; } && f && git add f",
           "cd() { builtin cd <primary>; }; cd <sibling> && git add f", "cd() { command cd <primary>; }; cd <sibling>; git add f",
           "function cd { builtin cd <primary>; }; cd <sibling> && git add f", "function cd() { builtin cd <primary>; }; cd <sibling> && git add f",
           "pushd() { builtin cd <primary>; }; cd <sibling> && pushd x && git add f", "popd() { builtin cd <primary>; }; cd <sibling> && popd && git add f",
           "builtin() { cd <primary>; }; cd <sibling> && builtin x && git add f", "command() { cd <primary>; }; cd <sibling> && command x && git add f",
           "alias gg='git -C <primary>'; gg add f", "shopt -s expand_aliases; alias gg='git -C <primary>'; gg add f", "alias g=git; alias gg='g -C <primary>'; gg add f",
           "alias cd='cd <primary>'; cd <sibling> && git add f", "alias g='cd <primary>'; cd <sibling> && g && git add f", "alias g='cd <primary>'; g; git add f",
           "alias cd='builtin cd <primary> #'; cd <sibling> && git add f", "alias pushd='cd <primary> #'; cd <sibling> && git add f"):
    D3(_c, "function:alias")
# .11 (S3): coproc, exec -a and time -p run the command they hold
for _c in ("coproc git add f", "coproc G { git add f; }", "coproc { git add f; }", "coproc G (git add f)", "exec -a x git add f", "exec -a x -l git add f",
           "time -p git add f", "time -p -p git add f", "nohup -- git add f"):
    D("A", _c, "primary", "fix3", "wrapper:coproc-time-exec")
for _c in ("cd <sibling> && coproc git -C <primary> add f", "cd <sibling> && exec -a x git -C <primary> add f", "cd <sibling> && time -p git -C <primary> add f",
           "time -p git -C <primary> add f", "coproc G { git -C <primary> add f; }", "time -p cd <primary> && git add f",
           "cd <sibling> && time -p cd <primary>; git add f", "cd <sibling> && exec -a x cd <primary>; git add f"):
    D3(_c, "wrapper:coproc-time-exec")
for _c in ("cd <sibling> && coproc { cd <primary>; }; git add f", "cd <sibling> && coproc cd <primary>; git add f", "coproc G { git add f; }", "time -p git add f"):
    A(_c, "sibling", "fix3", "wrapper:coproc-time-exec")
# .12 (S4): an output path is judged where it resolves, from a worktree too
for _c in ("git merge-file <primary>/f b c", "git bundle create <primary>/x HEAD", "git diff --output=<primary>/x", "git diff --output <primary>/x",
           "git log --output=<primary>/x", "git show --output=<primary>/x HEAD", "git archive -o <primary>/x.tar HEAD", "git archive --output=<primary>/x.tar HEAD",
           "git format-patch -o <primary> -1", "git format-patch --output-directory=<primary> -1", "git merge-file -L -p <primary>/f b c",
           "git -C <sibling> merge-file <primary>/f b c", "git merge-file $X b c"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "output-path")
for _c in ("git merge-file ../../../f b c", "git bundle create ../../../.git/HEAD HEAD", "git diff --output=../../../f", "git diff --output ../../../f",
           "git archive -o ../../../x.tar HEAD", "git format-patch -o ../../.. -1", "git bundle create ../../../x HEAD"):
    D("A", _c, "nested", "fix3", "output-path")
for _c in ("git merge-file ../primary/f b c", "git bundle create ../primary/x HEAD", "git diff --output=../primary/x"):
    D("A", _c, "sibling", "fix3", "output-path")
for _c in ("git merge-file f.txt b c", "git diff --output=out.patch", "git diff --output=/dev/null", "git bundle create x.bundle HEAD", "git archive -o x.tar HEAD",
           "git format-patch -o out -1", "git merge-file -p <primary>/f b c", "git bundle create <scratch>/x HEAD", "git diff --output=<scratch>/x"):
    for _cwd in ("nested", "sibling"):
        A(_c, _cwd, "fix3", "output-path")
# .13: a trap body is a command that may run anywhere
for _c in ("trap 'git -C <primary> add f' EXIT", 'trap "git -C <primary> add f" EXIT', "trap 'git add f' EXIT", "trap 'cd <primary>; git add f' EXIT",
           "cd <sibling> && trap 'git add f' EXIT", "cd <sibling> && trap -- 'git add f' EXIT", "trap 'git add f' SIGINT", "trap 'git add f' 0",
           "trap 'sh -c \"git add f\"' EXIT", "trap 'git add f' EXIT; cd <sibling>", "f() { git add f; }; trap f EXIT", "trap f EXIT; f() { git add f; }",
           "f() { git add f; }; cd <sibling> && trap f EXIT", "alias x='git add f'; trap x EXIT", "trap 'cd <primary>' ERR; git add f",
           "trap 'cd <primary>' DEBUG; cd <sibling> && git add f", "trap 'pushd <primary>' EXIT; cd <sibling> && git add f", "trap 'popd' ERR; cd <sibling> && git add f",
           "trap 'eval x' EXIT; cd <sibling> && git add f", "trap 'source x' EXIT; cd <sibling> && git add f", "trap '. x' EXIT; cd <sibling> && git add f"):
    D3(_c, "trap:body")
for _c in ("trap 'echo hi' EXIT; git add f", "trap - EXIT; git add f", "trap '' INT; git add f", "trap 'rm -f x' EXIT; git add f", "trap -p; git add f"):
    for _cwd in ("nested", "sibling"):
        A(_c, _cwd, "fix3", "trap:body")
for _c in ("trap 'git status' EXIT", "trap 'git log -1' EXIT"):
    for _cwd in ("primary", "nested"):
        A(_c, _cwd, "fix3", "trap:body")

# a `$( )` inside a function body runs where the function is called, like the body
for _c in ("f() { echo $(git add g); }; cd <primary> && f", "f() { echo $(git add g); }; cd <primary>; f", "f() { x=$(git add g); }; cd <primary> && f",
           "f() { echo `git add g`; }; cd <primary> && f", "f() { echo $(echo $(git add g)); }; cd <primary> && f"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "function:subst-body")
A("f() { echo $(git add g); }; f", "sibling", "fix3", "function:subst-body")
A("f() { echo $(git add g); }; cd <sibling> && f", "nested", "fix3", "function:subst-body")

# a name assigned by ${W:=x} or $[W=1], a prefix of a long flag that writes a file, and a trap body filled in at run time
for _c in ('W=; : ${W:=<primary>}; git -C "$W" add f', 'W=; echo "${W:=<primary>}"; git -C "$W" add f', 'W=<sibling>; echo $[W=1]; git -C "$W" add f'):
    D3(_c, "var:default-assign")
for _c in ("git diff --out=<primary>/x", "git diff --outpu <primary>/x", "git archive --outp=<primary>/x.tar HEAD", "git format-patch --output-d=<primary> -1"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "output-path")
for _c in ("git diff --out=x", "git diff --ext-dif", "git log --textc"):
    D("A", _c, "primary", "fix3", "output-path")
A('trap "$CLEANUP" EXIT; make test', "primary", "fix3", "trap:body")
D("A", 'trap "$CLEANUP" EXIT; git add f', "sibling", "fix3", "trap:body")
for _c in ("cd <sibling> && f() { echo $(cd <primary>; git add g); }; f", "f() { echo $(cd <primary>; git add g); }; cd <sibling> && f",
           "f() { x=$(git -C <primary> add g); }; f"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "function:subst-body")
A("f() { echo $(cd <sibling>; git add g); }; f", "nested", "fix3", "function:subst-body")

# the functions, aliases and redefinitions of the outer text reach a `$( )` body
for _c in ("alias gg='git -C <primary>'; echo $(gg add f)", "f() { cd <primary>; }; cd <sibling> && echo $(f; git add g)",
           "cd() { builtin cd <primary>; }; echo $(cd <sibling> && git add f)", "f() { cd <primary>; }; cd <sibling> && x=$(f; git add g)"):
    D3(_c, "function:alias")
for _c in ('W=<sibling>; echo ${a[W=1]}; git -C "$W" add f', 'W=<sibling>; echo ${x:W=1}; git -C "$W" add f', 'W=<sibling>; x=(a b); echo ${x[W=1]}; git -C "$W" add f'):
    D3(_c, "var:arith")
for _c in ("/usr/bin/time -f %e git -C <primary> add f", "/usr/bin/time -o out git -C <primary> add f"):
    D3(_c, "wrapper:coproc-time-exec")
A("alias gg='git status'; echo $(gg)", "primary", "fix3", "function:alias")


# ---- round 4 (nexus-h0krx.4): fail closed. Text the reader cannot follow is unresolved, and unresolved text with a git word is denied
def D4(cmd: str, tag: str, *more: str) -> None:
    for cwd in ("primary", "nested", "sibling"):
        D("A", cmd, cwd, "round4", "r4:" + tag, *more)


def A4(cmd: str, tag: str, cwds: tuple = ("primary", "nested", "sibling")) -> None:
    for cwd in cwds:
        A(cmd, cwd, "round4", "r4:" + tag)


# C1: an alias value with shell syntax is not spliced as words: the text is unresolved
for _c in ("alias git='true && git'\ngit add f", "alias git='true; git'\ngit add f", "alias git='cd . && git'\ngit add f",
           "alias git='echo x | git'\ngit add f", "alias git='(git'\ngit add f", "alias git='cd <primary> && git'\ngit add f",
           "cd <sibling>\nalias git='cd <primary> && git'\ngit add f", "alias g='cd <primary> && git'\ng add f",
           "cd <sibling>\nalias g='cd <primary> && git'\ng add f", "alias g='ls; cd <primary>; git add f'\ncd <sibling>\ng",
           "alias g='ls; cd <primary>; git add f'; cd <sibling>; g", "alias g=$'cd'\ncd <sibling>\ng <primary>; git add f",
           "alias g=$X\ncd <sibling>\ng <primary>; git add f", "alias g='git '; alias a='-C <primary>'; g a add f",
           "cd <sibling> && alias g='git '; alias a='-C <primary>'; g a add f", "alias g='git '\nalias a='-C <primary>'\ncd <sibling>\ng a add f",
           "alias git='git & git'\ngit add f", "alias git='git > /dev/null; git'\ngit add f", "alias git='git \"x\" ; git'\ngit add f",
           "alias git=\"git \\$(true)\"\ngit add f", "alias git='git `true`'\ngit add f", "alias git='true\ngit'\ngit add f",
           "cd <sibling> && alias git='git\t'; git status"):
    D4(_c, "alias")
A4("alias g='git status'\ng", "alias")
A4("alias g='git log'; g -1", "alias")
A4("cd <sibling> && alias g='git status'; g", "alias")

# C2: a trap body with a quote, an escape, an expansion or an alias word is unresolved; a trap command spelled through a variable too
for _c in ("cd <sibling> && trap 'c\"\"d <primary>' DEBUG; git add f", "cd <sibling> && trap \"c''d <primary>\" DEBUG; git add f",
           "cd <sibling> && trap 'c\\d <primary>' DEBUG; git add f", "cd <sibling> && trap 'pu\"\"shd <primary>' DEBUG; git add f",
           "cd <sibling> && trap 'so\"\"urce x' DEBUG; git add f", "cd <sibling> && trap 'builtin c\"\"d <primary>' DEBUG; git add f",
           "cd <sibling> && trap 'c\"\"d '<primary> DEBUG; git add f", "cd <sibling>\nalias g='cd <primary>'\ntrap g DEBUG\ngit add f",
           "cd <sibling> && alias g='cd <primary>'; trap g DEBUG; git add f", "cd <sibling> && trap g DEBUG; alias g='cd <primary>'; git add f",
           "cd <sibling> && T=trap; $T 'cd '<primary> DEBUG; git add f", "cd <sibling> && T=trap; $T \"cd <primary>\" DEBUG; git add f",
           "T=trap; cd <sibling>; $T 'cd '<primary> DEBUG; git add f", "cd <sibling> && trap 'c{d,} <primary>' DEBUG; git add f",
           "cd <sibling> && trap 'cd $D' DEBUG; D=<primary>; git add f", "cd <sibling> && trap \"$@\" DEBUG; git add f",
           "f() { trap \"$@\"; }; cd <sibling> && f 'cd '<primary> DEBUG; git add f", "cd <sibling> && trap 'echo \"x\"' EXIT; git status",
           "cd <sibling> && trap 'rm -rf \"$T\"' EXIT; git status"):
    D4(_c, "trap")
for _c in ("trap 'git status' EXIT", "trap 'git status' EXIT; git status", "trap 'git log -1' EXIT", "cd <sibling> && trap 'rm -f x' EXIT; git status"):
    A4(_c, "trap", ("primary", "nested"))
A4("cd <sibling> && trap 'rm -f x' EXIT; git status", "trap", ("sibling",))

# S3: a command word that is an expansion of an unknown name, or of one assigned where it is not for certain, with git in the text
for _c in ("cd <sibling> && G=\"git -C <primary>\"; $G add f", "cd <sibling> && X=cd; $X <primary>; git add f", "cd <sibling> && $G add f",
           "G=\"git -C <primary>\"; cd <sibling> && $G add f", "cd <sibling> && G=\"git -C <primary>\" && $G add f",
           "X=cd; cd <sibling>; $X <primary>; git add f", "cd <sibling> && read X; $X <primary>; git add f", "cd <sibling>; $X <primary>; git add f",
           "cd <sibling> && \"$X\" <primary>; git add f", "cd <sibling> && ${X} <primary>; git add f", "cd <sibling> && $1 <primary>; git add f",
           "cd <sibling> && \"$@\"; git add f", "cd <sibling> && env $X <primary>; git add f", "cd <sibling> && sudo $X <primary>; git add f",
           "cd <sibling> && $(echo cd) <primary>; git add f", "cd <sibling> && `echo cd` <primary>; git add f", "$X; git status",
           "for t in a b; do $t; done; git status"):
    D4(_c, "command-word")
for _c in ("G=git; $G status", "$CLAUDE_PROJECT_DIR/x.sh; git status", "make test && $(git rev-parse --show-toplevel)/scripts/x.sh; git status",
           "\"$(git rev-parse --show-toplevel)/scripts/x.sh\"; git status", "$X; make test"):
    A4(_c, "command-word")

# S2: an unquoted expansion used as a git argument: its name unknown, its value holding whitespace, or IFS assigned in the text
for _c in ("OPTS=\"-C <primary>\"\ncd <sibling>\ngit $OPTS add f", "OPTS=\"-C <primary>\"; cd <sibling>; git $OPTS add f",
           "cd <sibling> && OPTS=\"-C <primary>\" && git $OPTS add f", "W=\"<primary> add\"; git -C $W f", "cd <sibling>; W=\"<primary> add\"; git -C $W f",
           "IFS=:; W=<primary>:add; git -C $W f", "cd <sibling>; IFS=:; W=<primary>:add; git -C $W f", "cd <sibling> && git $OPTS add f",
           "cd <sibling>; git -C $W status", "cd <sibling> && OPTS=\"-C <primary>\"; git \"$OPTS\" add f", "cd <sibling> && git add $F",
           "cd <sibling> && git log $REV", "O=\"--output=<primary>/x\"; cd <sibling>; git diff $O", "cd <sibling> && O=\"--output=<primary>/x\" && git diff $O",
           "O=\"--output=<primary>/x\"; cd <sibling>; git diff \"$O\"", "V=-C; cd <sibling>; git $V <primary> add f", "V=-C; cd <sibling>; git \"$V\" <primary> add f",
           "cd <sibling>; git {-C,<primary>} add f", "cd <sibling>; git $@ status", "cd <sibling>; git -C $1 status", "cd <sibling> && for f in a b; do git add $f; done",
           "cd <sibling> && git \"$@\" status"):
    D4(_c, "word-split")
for _c in ("cd <sibling> && W=<sibling>; git -C $W status", "cd <sibling> && W=<sibling>; git -C \"$W\" status", "cd <sibling> && git commit -m \"$MSG\"",
           "cd <sibling> && git add \"$F\"", "cd <sibling> && git log \"$REV\"", "cd <sibling> && for f in a b; do git add \"$f\"; done",
           "cd <sibling> && git log $(git rev-parse HEAD)", "cd <sibling> && B=main && git log $B..HEAD"):
    A4(_c, "word-split", ("sibling",))
A4("W=<sibling>; git -C $W status", "word-split")

# S1: format-patch and archive read -o inside a short cluster, the value glued or the next word
for _c in ("git format-patch -ko ../../../d -1", "git format-patch -no ../../../d -1", "git format-patch -so ../../../d -1", "git format-patch -ko../../../d -1",
           "git format-patch -no../../../d -1", "git format-patch -so../../../d -1", "git format-patch -ksno ../../../d -1", "git archive -ko ../../../x.tar HEAD",
           "git archive -vo ../../../x.tar HEAD", "git format-patch -ko x/../../../../d -1"):
    D("A", _c, "nested", "round4", "r4:cluster-o")
for _c in ("git format-patch -ko <primary>/d -1", "git format-patch -ko<primary>/d -1", "git format-patch -no <primary>/d -1", "git format-patch -ko $X -1"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "round4", "r4:cluster-o")
for _c in ("git format-patch -ko out -1", "git format-patch -k -1", "git format-patch -1", "git format-patch -ko /dev/null -1", "git archive -vo x.tar HEAD",
           "git format-patch -Sfoo -1"):
    for _cwd in ("nested", "sibling"):
        A(_c, _cwd, "round4", "r4:cluster-o")

# wrappers: an option cluster is read letter by letter, the valued letter takes the glued rest or the next word
for _c in ("cd <sibling> && exec -la x git -C <primary> add f", "cd <sibling> && /usr/bin/time -ao x git -C <primary> add f",
           "cd <sibling> && /usr/bin/time -a -o x git -C <primary> add f", "cd <sibling> && /usr/bin/time -ox git -C <primary> add f", "cd <sibling> && exec -lax git -C <primary> add f",
           "cd <sibling> && exec -a x -l git -C <primary> add f", "cd <sibling> && sudo -nu root git -C <primary> add f", "cd <sibling> && sudo -uroot git -C <primary> add f",
           "cd <sibling> && sudo -nuroot git -C <primary> add f", "cd <sibling> && env -iu X git -C <primary> add f", "cd <sibling> && env -uX git -C <primary> add f",
           "cd <sibling> && env -iC <primary> git add f", "cd <sibling> && env -C<primary> git add f", "cd <sibling> && nice -n5 git -C <primary> add f",
           "cd <sibling> && nice -n 5 git -C <primary> add f", "cd <sibling> && timeout -k5 10 git -C <primary> add f", "cd <sibling> && timeout -s KILL 10 git -C <primary> add f",
           "cd <sibling> && command -p git -C <primary> add f", "cd <sibling> && nohup git -C <primary> add f", "cd <sibling> && time -p git -C <primary> add f",
           "cd <sibling> && /usr/bin/time -f %e git -C <primary> add f", "cd <sibling> && /usr/bin/time -pa -o x git -C <primary> add f"):
    D4(_c, "wrapper-cluster")
for _c in ("exec -la x git add f", "/usr/bin/time -ao x git add f"):  # the cluster hides nothing: the command runs where the shell is
    D("A", _c, "primary", "round4", "r4:wrapper-cluster")
    A(_c, "nested", "round4", "r4:wrapper-cluster")
    A(_c, "sibling", "round4", "r4:wrapper-cluster")
for _c in ("exec -la x git status", "cd <sibling> && /usr/bin/time -ao x git status", "cd <sibling> && sudo -nu root git status", "cd <sibling> && env -iu X git status"):
    A4(_c, "wrapper-cluster", ("primary", "sibling"))

# `-c core.worktree=<dir>` aims a command at that tree; a relative one reads from the git dir and is not placed
for _c in ("cd <sibling> && git -c core.worktree=<primary> add f", "cd <sibling> && git -c core.worktree=../../.. add f",
           "cd <sibling> && git -c core.worktree=<primary> status", "cd <sibling> && git -c core.worktree=$X add f"):
    D4(_c, "core-worktree")
A("cd <sibling> && git -c core.worktree=<sibling> status", "sibling", "round4", "r4:core-worktree")
for _c in ("cd <sibling> && {git,-C,<primary>,add,f}", "cd <sibling> && /usr/bin/gi[t] add f", "cd <sibling> && /usr/bin/gi? add f"):
    D4(_c, "command-word")
for _c in ("cd <sibling> && sudo --user root git -C <primary> add f", "cd <sibling> && env -a x git -C <primary> add f"):
    D4(_c, "wrapper-cluster")
for _c in ("K=\"core.worktree=<primary>\"; cd <sibling>; git -c \"$K\" add f", "cd <sibling> && K=\"core.worktree=<primary>\" && git -c \"$K\" add f",
           "cd <sibling> && git -c \"$K\" status"):
    D4(_c, "core-worktree")
for _c in ("cd <sibling> && git -c user.name=\"$N\" status", "cd <sibling> && ls *.md status", "cd <sibling> && [ -f x ] && git status",
           "cd <sibling> && [[ -f x ]] && git status"):
    A4(_c, "command-word", ("sibling",))
# a word spelled with an ANSI-C escape holds git without a git word in the text
for _c in ("cd <sibling> && $'\\x67it' -C <primary> add f", "cd <sibling> && $'\\x63d' <primary>; git add f"):
    D4(_c, "command-word")
A4("cd <sibling> && echo $'a\\nb'", "command-word", ("sibling",))

# words that are not commands (operands of `[[ ]]`, case patterns, arithmetic, array elements) are not command words; the shapes that
# only look like them (a spaced `( (`, a quoted `((`, a command after `esac`, `]]` or the array) are
for _c in ("case $x in a) echo 1;; *) echo 2;; esac; git status", "case \"$1\" in start) echo s;; -h|--help) echo h;; *) echo d;; esac\ngit status",
           "case $x in\n  a*) echo 1 ;;\n  $y) echo 2 ;;\n  *) echo 3 ;;\nesac\ngit log -1", "[[ -n $a && $b == x ]] && git status",
           "[[ $a == b || $c == d* ]]; git status", "if [[ -n $a && $b == x ]]; then git status; fi", "(( a && $b )); git status", "args=(\"$@\"); git status",
           "files=( $a $b ); git status", "files=( $(ls) ); git status", "declare -a arr=( $a $b ); git status", "x=$(( $a + 1 )); git status",
           "for ((i=0;i<$n;i++)); do git status; done", "if (( $n > 1 )); then git status; fi"):
    A4(_c, "not-a-command-word")
for _c in ("( ( $X -C <primary> add f ) ); git status", "echo '(('; ( ( $X -C <primary> add f ) ); git status", "(( 1 )); ( ( $X ) ); git status",
           "x=$( ( $X -C <primary> add f ) ); git status", "[[ -n x ]]; $X <primary>; git add f", "case x in a) true;; esac; $X <primary>; git add f",
           "case x in a) $X <primary>;; esac; git add f", "case x in\na) $X <primary>;;\nesac\ngit add f", "a=( x ); $X <primary>; git add f",
           "a=( ); $X <primary>; git add f", "cd <sibling> && [[ -n x ]] && $X <primary>; git add f", "cd <sibling> && x=$( $X <primary> ); git add f"):
    D4(_c, "command-word")


# ---- round 5 (nexus-h0krx.4): a git word hidden by quotes or backslashes is still a git word; `[[` opens a test only as a command's first word
def D5(cmd: str, tag: str) -> None:
    for cwd in ("primary", "nested", "sibling"):
        D("A", cmd, cwd, "round5", "r5:" + tag)


def A5(cmd: str, tag: str, cwds: tuple = ("primary", "nested", "sibling")) -> None:
    for cwd in cwds:
        A(cmd, cwd, "round5", "r5:" + tag)


# C1: the git-word test of the unresolved-text deny strips quotes and backslashes from each word, alias values and trap bodies included
for _c in ("alias h='gi\"\"t'\ncd <primary>\nh add f", "alias h='gi\"\"t'\nh -C <primary> add f", "alias h='g\\it'\nh -C <primary> add f",
           "alias h=\"g'i't\"\nh -C <primary> add f", "alias h=\"\\\"g'i't\\\"\"\nh -C <primary> add f",
           "alias h='cd <primary>;echo'\nh\ngi\"\"t add f", "alias g='cd <primary> && gi\"\"t'\ng add f",
           "cd <sibling>\nalias g='cd <primary> && gi\"\"t'\ng add f", "alias h='gi\"\"t'; cd <primary>; h add f",
           "cd <sibling> && alias h='g\\it'; h -C <primary> add f", "alias h=g\\it\ncd <primary>\nh add f",
           "trap 'c\"\"d <primary>' DEBUG; gi\"\"t add f", "trap 'c\"\"d <primary>' DEBUG; g\\it add f", "trap 'c\"\"d <primary>' DEBUG; \"gi\"t add f",
           "cd <sibling> && trap 'c\"\"d <primary>' DEBUG; gi\"\"t add f", "cd <sibling> && trap 'c\\d <primary>' DEBUG; g\\it add f",
           "cd <sibling> && trap \"c''d <primary>\" DEBUG; 'g'i't' add f", "cd <sibling> && trap 'c\"\"d <primary>' DEBUG; $'gi\\x74' add f",
           "alias h=$'gi\\x74'\ncd <primary>\nh add f", "alias h=$'gi''t'\ncd <primary>\nh add f",
           "alias h='gi\\\nt'\ncd <primary>\nh add f"):
    D5(_c, "quoted-git")
# a quote or an escape with no git word anywhere in the text is not denied, and a git word split across two words is not one
for _c in ("alias h='\"ls\"'\nh -l", "cd <sibling> && alias h='l\\s'; h -l", "cd <sibling> && trap 'echo \"x\"' EXIT; echo \"gi\" \"t\"",
           "cd <sibling> && echo \"gi\" t \"d\"; ls"):
    A5(_c, "quoted-git", ("sibling",))
# C2: `[[` opens a test only as the command's first word (after `if`, `!`, `{` and the like)
for _c in ("echo [[; read X; $X <primary>; git add f", "cd <primary>; echo [[; $(echo git) add f", "cd <primary>; echo [[; X=$(echo git); $X add f",
           "cd <primary>; read G; : [[ ; $G add f", "cd <primary>; read G; printf %s [[ ; $G add f", "cd <primary>; read G; \"[[\" ; $G add f",
           "cd <primary>; read G; test [[ ; $G add f", "cd <primary>; read G; ':' [[ ; $G add f", "cd <primary>; read G; echo [[ ]] ; $G add f",
           "cd <primary>; read G; X=1 [[ ; $G add f", "cd <primary>; read G; env [[ ; $G add f", "cd <primary>; read G; [[ x ]]; \"[[\"; $G add f",
           "cd <primary>; read G; echo [[; [[ x ]]; $G add f", "cd <primary>; read G; { echo [[; }; $G add f", "cd <primary>; read G; echo [[ && $G add f",
           "cd <primary>; read G\necho [[\n$G add f"):
    D5(_c, "command-word")
for _c in ("cd <sibling> && read G && [[ -n $G && $G == x ]] && git status", "[[ x ]] && [[ -n $a && $b == y ]]; git status",
           "! [[ -n $a && $b == x ]] && git status", "{ [[ -n $a && $b == x ]]; } && git status", "while [[ -n $a && $b == x ]]; do git status; done",
           "[[ -n $a &&\n $b == x ]]; git status"):
    A5(_c, "not-a-command-word")
# a git command the reader assembled from names holds no git word in the text, and text it cannot follow is denied all the same
for _c in ("cd <sibling>; alias h='cd <primary>; echo'; h; G=gi; H=t; $G$H add f", "alias h='cd <primary>; echo'\nh\nG=gi; H=t\n$G$H add f",
           "cd <sibling> && alias h='cd <primary>; echo'; G=g; H=it; h; $G$H add f", "cd <sibling>; trap 'c\"\"d <primary>' DEBUG; G=gi; H=t; $G$H add f"):
    D5(_c, "assembled-git")
