# SPDX-License-Identifier: AGPL-3.0-or-later
"""Program-running variables the reader does not see as a ``NAME=value`` word, and the ``ext::`` URL (RDR-260, nexus-h0krx.21).

A review of 8161feb838 showed each of these text forms set ``GIT_CONFIG_COUNT`` (or another program-running name) for a read verb
that passed from the main checkout, and real git ran the program. Row A now denies, for a command that targets the main checkout: a
``PROGRAM_ENV`` name anywhere in the text (quotes and backslashes removed), ``.``, ``source`` and ``eval``, a name the shell fills in
after ``export``/``declare``/``env``/``read``, ``env -S``, ``set -k``/``set -a`` and a name spelled in ``$'..'`` escapes. A worktree
sources an environment file every day, so none of these denies from a linked worktree. ``tests/_git_target_cases.py`` imports this
module after its own rows.
"""
from __future__ import annotations

from tests._git_target_cases import A, D

_V = "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=touch"
# (name of the escape, the text with `git status` as the verb)
_ESCAPES = (
    ("source-dot", ". ./envfile; git status"), ("source", "source ./envfile && git status"),
    ("eval", "eval 'export " + _V + "'; git status"), ("eval-dq", 'eval "export GIT_CONFIG_COUNT=1"; git status'),
    ("indirect-export", "n=GIT_CONFIG_COUNT; export $n=1; git status"), ("indirect-env", "n=GIT_CONFIG_COUNT; env $n=1 git status"),
    ("indirect-declare", "n=GIT_CONFIG_COUNT; declare -x $n=1; git status"), ("indirect-quoted", 'n=GIT_CONFIG_COUNT; export "$n=1"; git status'),
    ("indirect-env-a", 'a="GIT_CONFIG_COUNT=1"; env $a git status'),
    ("split-pieces", "n=GIT_CONFIG_; export ${n}COUNT=1; git status"), ("split-words", "n=GIT_CONFIG_; m=COUNT; export $n$m=1; git status"),
    ("env-S", "env -S '" + _V + "' git status"), ("env-split-string", "env --split-string='GIT_CONFIG_COUNT=1' git status"),
    ("env-cluster-S", "env -iS 'GIT_CONFIG_COUNT=1' git status"),
    ("attached-S-home", 'env -S"HOME=<scratch>" git status'), ("attached-S-params", "env -S'GIT_CONFIG_PARAMETERS=x' git status"),
    ("attached-S-bare", "env -SGIT_CONFIG_PARAMETERS=x git status"), ("attached-S-cluster", 'env -iS"HOME=<scratch>" git status'),
    ("attached-S-xdg", 'env -S"XDG_CONFIG_HOME=<scratch>" git status'), ("attached-S-plain", 'env -S"LC_ALL=C" git status'),
    ("nameref-declare", "declare -n r=HOME; r=<scratch>; git status"), ("nameref-typeset", "typeset -n r=HOME; r=<scratch>; git status"),
    ("nameref-local", "local -n r=HOME; r=<scratch>; git status"), ("nameref-xdg", "declare -n r=XDG_CONFIG_HOME; r=<scratch>; git status"),
    ("nameref-indirect", "x=HOME; declare -n r=$x; r=<scratch>; git status"), ("nameref-cluster", "declare -rn r=HOME; r=<scratch>; git status"),
    ("nameref-plain", "declare -n r=LC_ALL; r=C; git status"),
    ("set-k", "set -k; git status " + _V), ("set-a", "set -a; . ./f; git status"), ("set-a-only", "set -a; x=1; git status"),
    ("printf-v", "printf -v GIT_CONFIG_COUNT 1; export GIT_CONFIG_COUNT; git status"), ("read", "read GIT_CONFIG_COUNT <<< 1; export GIT_CONFIG_COUNT; git status"),
    ("colon-default", ": ${GIT_CONFIG_COUNT:=1}; export GIT_CONFIG_COUNT; git status"),
    ("for", "for GIT_CONFIG_COUNT in 1; do export GIT_CONFIG_COUNT; done; git status"), ("let", "let GIT_CONFIG_COUNT=1; export GIT_CONFIG_COUNT; git status"),
    ("mapfile", "mapfile GIT_CONFIG_COUNT <<< 1; export GIT_CONFIG_COUNT; git status"), ("getopts", "getopts a GIT_CONFIG_COUNT; export GIT_CONFIG_COUNT; git status"),
    ("declare-n", "declare -n r=GIT_CONFIG_COUNT; r=1; export GIT_CONFIG_COUNT; git status"), ("bare-export", "export GIT_CONFIG_COUNT; git status"),
    ("printf-v-indirect", "n=GIT_CONFIG_; printf -v ${n}COUNT 1; git status"), ("read-indirect", "n=GIT_CONFIG_; read ${n}COUNT <<< 1; git status"),
    ("split-quotes", "export GIT_CONFIG_\"COUNT\"=1; git status"), ("split-backslash", "export GIT_CONF\\IG_COUNT=1; git status"),
    ("ansi-c", "export $'GIT\\x5fCONFIG_COUNT'=1; git status"), ("subst-name", "export $(printf GIT_CONFIG_COUNT)=1; git status"),
)
for _name, _cmd in _ESCAPES:
    _tag = "A:hidenv:" + _name
    D("A", _cmd, "primary", "A:hidenv", _tag)
    D("A", _cmd.replace("git status", "git -C <primary> status"), "nested", "A:hidenv", "A:hidenv-C")
    D("A", "cd <primary> && " + _cmd, "sibling", "A:hidenv", "A:hidenv-cd")
    A(_cmd, "nested", "A:hidenv-worktree")  # the same text in a linked worktree is no write to the main checkout
    A(_cmd, "sibling", "A:hidenv-worktree")

# env -S naming a git dir hides the target from the reader: unresolved, so denied from every directory
for _c in ('env -S"GIT_DIR=<common> GIT_WORK_TREE=<primary>" git add f.txt', 'env -S"GIT_DIR=<common>" git status', "env -S'GIT_INDEX_FILE=<common>/index' git status",
           "env -iS'GIT_WORK_TREE=<primary>' git status", "env --split-string='GIT_DIR=<common>' git status"):
    for _cwd in ("primary", "nested", "sibling"):
        D("A", _c, _cwd, "A:hidenv", "A:hidenv:attached-S-gitdir")
A('env -S"LC_ALL=C" git status', "nested", "A:hidenv-worktree")
A('env -S"HOME=<scratch>" git status', "sibling", "A:hidenv-worktree")

# the verb that is not on the allowlist is denied either way; a read verb and `n=X; env $n=1 git commit` show the splice is read
D("A", "n=X; env $n=1 git commit -m x", "primary", "A:hidenv", "A:hidenv:env-splice")
D("A", "a='GIT_CONFIG_COUNT=1'; env $a git commit -m x", "primary", "A:hidenv", "A:hidenv:env-splice")

# ext:: runs its command when the protocol is allowed, and a config file the agent wrote (HOME, XDG_CONFIG_HOME) can allow it
for _c in ("git fetch ext::touch", "git fetch 'ext::sh -c touch'", "git fetch ext\\::x", "git fetch EXT::x", "GIT_ALLOW_PROTOCOL=ext git fetch ext::x"):
    D("A", _c, "primary", "A:hidenv", "A:hidenv:ext")
D("A", "git -C <primary> fetch ext::touch", "nested", "A:hidenv", "A:hidenv:ext")
A("git fetch ext::touch", "nested", "A:hidenv-worktree")

# the scan reads text, not roles: a grep for a name denies from the primary, and passes from a worktree
for _c in ("git log --grep=GIT_CONFIG_COUNT", "git grep GIT_SSH", "git log --grep=ext::", "git grep -n HOME="):
    D("A", _c, "primary", "A:hidenv", "A:hidenv:scan-false-deny")
    A(_c, "nested", "A:hidenv-worktree")

# what the scan does not catch, and why it is allowed: nothing is set
for _c in ("export -p; git status", "echo $HOME; git status", "git grep EDITOR", "git log --grep=PAGER", "set -eu; git status",
           "set -o pipefail; git status", "set -x; git status", "let i=1; git status", "read -r line < /dev/null; git status",
           "printf '%s\\n' hi; git status", "export LC_ALL=C; git status", "echo exit; git log -1", "n=X; env $n=1 git status"):  # the last: the spliced X=1 is read and is no program name
    A(_c, "primary", "A:hidenv-unrelated")
