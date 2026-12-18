# SPDX-License-Identifier: AGPL-3.0-or-later
"""Words the guard could not read, in the subagent git guard's case table (RDR-260, nexus-h0krx.14 to .18).

Five escapes, each found in review and each a place where the reader took text for something it is not:

* .14  ``"$@"`` and ``"${arr[@]}"`` are many words, any of which may be a flag (``--output=<primary>/x``);
* .15  a ``$(...)`` or backtick substitution can be a whole flag (``git diff $(echo --output=<primary>/x)``);
* .16  ``eval``, ``source``, ``.`` and zsh's ``chdir`` before a git write may move the shell to the main checkout;
* .17  ``sudo -D <dir>``, ``--chdir`` and ``-R`` run the git that follows somewhere else;
* .18  a glob or an expansion in command position, followed by an option rather than a verb, hides the git word from the text test.

Each escape has its control: the ordinary worktree form stays allowed. ``tests/_git_target_cases.py`` imports this module after
its own rows, so these append to its ``CASES``.
"""
from __future__ import annotations

from tests._git_target_cases import A, D

_WT = ("nested", "sibling")

# ---- .14: a positional or array expansion is several words, and any of them can be a flag ---------------------------------------------
for _c in ('git diff "$@"', 'git diff "${args[@]}"', 'git log "$@"', 'git show "${@:2}"', 'git diff --stat "${a[@]}" HEAD', 'git format-patch "$@"',
           'git archive "$@"', 'git diff x"$@"', 'git diff "${!a[@]}"', 'git log "${a[@]/x/y}"', 'git diff "$@" > /dev/null'):
    for _cwd in _WT:
        D("A", _c, _cwd, "h14", "h14:array-word")
for _c in ('git diff "$@"', 'git log "${args[@]}"', 'git show "$@"'):  # run in the main checkout the same word is a flag that writes there
    D("A", _c, "primary", "h14", "h14:array-word-primary")
for _c in ('git add "$@"', 'git commit -m "$MSG"', 'git add "${files[@]}"', 'git diff --stat HEAD', 'git log "$REV"', 'git diff "$F"', 'git checkout -q "$@"'):
    for _cwd in _WT:
        A(_c, _cwd, "h14", "h14:array-control")  # a verb that takes no output flag, and one quoted name, stay allowed from a worktree

# ---- .15: a substitution can supply a whole flag ----------------------------------------------------------------------------------------
for _c in ("git diff $(echo --output=<primary>/x)", "git diff `echo --output=<primary>/x`", 'git diff "$(echo --output=<primary>/x)"',
           "git log $(printf %s --output=<primary>/x)", "git diff HEAD $(cat flags.txt)", "git format-patch $(echo -o <primary>) -1",
           "git archive $(echo -o <primary>/x.tar) HEAD", "git show $(git rev-parse --flags --output=<primary>/x)", "git diff $(git rev-parse $X)",
           "git diff $(echo a; git rev-parse HEAD)", "git diff -$(echo -output=<primary>/x)"):
    for _cwd in _WT:
        D("A", _c, _cwd, "h15", "h15:subst-flag")
D("A", "git diff $(echo --output=<primary>/x)", "primary", "h15", "h15:subst-flag-primary")
for _c in ("git log $(git rev-parse HEAD)", 'git log "$(git rev-parse HEAD)"', 'git diff "$(git merge-base HEAD origin/develop)"..HEAD',
           "git diff --stat $(git rev-parse --short HEAD)", "git log -1 --format=%h $(git rev-parse --abbrev-ref HEAD)", "git diff --output=<scratch>/x",
           "git log --format=\"$(echo %h)\"", "git add f.txt $(git rev-parse HEAD)", "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\"",
           "git log $(git branch --show-current)"):
    for _cwd in _WT:
        A(_c, _cwd, "h15", "h15:subst-control")

# ---- .16: eval, source, . and chdir before a git write ---------------------------------------------------------------------------------
for _c in ('eval "cd <primary>"; git add f.txt', 'eval "cd <primary>" && git add f.txt', "source ./env.sh; git add f.txt", ". ./env.sh && git add f.txt",
           "chdir <primary> && git add f.txt", 'builtin eval "cd <primary>" && git add f.txt', 'eval "$X" && git add f.txt', "source ./env.sh\ngit add f.txt",
           'command . ./env.sh && git commit -m x', 'true && eval "cd <primary>"; git add f.txt', '( eval "cd <primary>"; git add f.txt )'):
    for _cwd in _WT:
        D("A", _c, _cwd, "h16", "h16:moves-dir")
for _cwd in _WT:
    A("chdir <sibling> && git add f.txt", _cwd, "h16", "h16:chdir-model")  # zsh's chdir is read as cd: a worktree stays a worktree
    A("chdir <nested> && git add f.txt", _cwd, "h16", "h16:chdir-model")
    A("git add f.txt && source ./env.sh", _cwd, "h16", "h16:after-git")  # the git ran before the text did
    A('git add f.txt; eval "cd <primary>"', _cwd, "h16", "h16:after-git")
    A("source ./env.sh", _cwd, "h16", "h16:alone")
    A('eval "echo hi"', _cwd, "h16", "h16:alone")
D("A", "chdir <primary> && git add f.txt", "sibling", "h16", "h16:chdir-model")
D("A", "chdir <primary>; git add f.txt", "nested", "h16", "h16:chdir-model")

# ---- .17: sudo -D, --chdir and -R move the git that follows ----------------------------------------------------------------------------
for _c in ("sudo -D <primary> git add f.txt", "sudo --chdir=<primary> git add f.txt", "sudo --chdir <primary> git add f.txt", "sudo -R <primary> git add f.txt",
           "sudo -nD <primary> git add f.txt", "sudo -D<primary> git add f.txt", "w=sudo; $w -D <primary> git add f.txt", "sudo --chroot=<primary> git add f.txt",
           "sudo -u root -D <primary> git add f.txt", "sudo -D $X git add f.txt",
           "sudo --chdir=<primary> -u root git commit -m x", "w=sudo; $w --chdir=<primary> git add f.txt", "w='sudo -D <primary>'; $w git add f.txt"):
    for _cwd in _WT:
        D("A", _c, _cwd, "h17", "h17:sudo-dir")
for _cwd in _WT:
    A("sudo git add f.txt", _cwd, "h17", "h17:sudo-control")
    A("sudo -u root git add f.txt", _cwd, "h17", "h17:sudo-control")
    A("sudo -D <nested> git add f.txt", _cwd, "h17", "h17:sudo-control")
    A("sudo --chdir=<sibling> git add f.txt", _cwd, "h17", "h17:sudo-control")
    A("sudo -D <primary> git status", _cwd, "h17", "h17:sudo-control")  # a read-only git passes in the main checkout
A("sudo -D <sibling> git add f.txt", "primary", "h17", "h17:sudo-control")  # moved off the primary into a worktree
D("A", "sudo -D <primary> git add f.txt", "primary", "h17", "h17:sudo-dir")

# ---- .18: a glob or an expansion in command position, then an option, then the verb ----------------------------------------------------
for _c in ("/usr/bin/gi? -C <primary> add f.txt", "/usr/bin/gi[t] -C <primary> add f.txt", "$'g'$'it' -C <primary> add f.txt", "$G -C <primary> add f.txt",
           '"$G" -c core.pager=x -C <primary> add f.txt', "$'g'$'it' add f.txt", "/usr/bin/gi* --git-dir <common> add f.txt", "${G} --work-tree=<primary> add f.txt",
           "$G --no-pager -C <primary> commit -m x", "$'g'it -C <primary> add f.txt", '$"g"$"it" -C <primary> add f.txt', "/usr/bin/g?t -P -C <primary> add f.txt"):
    for _cwd in _WT:
        D("A", _c, _cwd, "h18", "h18:option-after-word")
for _c in ("$MAKE -C build all", "$PY -c 'print(1)'", "/usr/bin/pyth? -c x", "$TAR -C out -xf a.tar", "$SH -c 'ls'", "$X --version"):
    for _cwd in _WT:
        A(_c, _cwd, "h18", "h18:option-control")  # no git verb follows the option: not a git command
# a sudo that moves the command into a worktree is read as that worktree: from the main checkout it is no longer a write there
for _c in ("sudo -D <nested> git commit -m x", "sudo --chdir=<nested> git commit -m x"):
    A(_c, "primary", "h17", "h17:sudo-control")

# text the shell ran leaves the directory unknown; a read-only git there still passes, as it does in a worktree (nexus-h0krx.21)
for _c in ("source ./env.sh; git status", ". ./env.sh && git log -1", 'eval "export X=1"; git diff --stat', "source ./env.sh && git -C <sibling> add f.txt",
           "source ./env.sh; cd <sibling> && git add f.txt", "source ./env.sh; git -C <nested> commit -m x"):
    for _cwd in _WT:
        A(_c, _cwd, "h16", "h16:read-only")
D("A", "source ./env.sh; cd $X && git add f.txt", "nested", "h16", "h16:moves-dir")
D("A", "source ./env.sh; git -C ../.. add f.txt", "nested", "h16", "h16:moves-dir")
