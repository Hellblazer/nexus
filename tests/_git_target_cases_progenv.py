# SPDX-License-Identifier: AGPL-3.0-or-later
"""The program-running environment variables of the subagent git guard's case table (RDR-260, nexus-h0krx.21).

A read verb from the main checkout passes row A, so ``GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=touch
git status`` ran a program there. Row A now denies a git command that targets the primary when the text assigns, exports or ``env``-sets
any name in ``_git_target_tables.PROGRAM_ENV`` (or ``GIT_CONFIG_KEY_<n>`` / ``GIT_CONFIG_VALUE_<n>``), the way it has denied
``PAGER`` and ``EDITOR``. In a linked worktree the same text is not a write to the main checkout and passes. ``tests/_git_target_cases.py``
imports this module after its own rows, so these append to its ``CASES`` in order.
"""
from __future__ import annotations

from tests._git_target_cases import A, D

_FSMON = "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=touch"

# (assignment text, the git command it is set for, the table name it exercises)
_PREFIX = (
    (_FSMON, "git status", "GIT_CONFIG_COUNT"), (_FSMON, "git status", "GIT_CONFIG_KEY_"), (_FSMON, "git status", "GIT_CONFIG_VALUE_"),
    ("GIT_CONFIG_PARAMETERS=\"'core.fsmonitor'='touch'\"", "git status", "GIT_CONFIG_PARAMETERS"),
    ("GIT_CONFIG_GLOBAL=<scratch>/x", "git log", "GIT_CONFIG_GLOBAL"), ("GIT_CONFIG_SYSTEM=<scratch>/x", "git log", "GIT_CONFIG_SYSTEM"),
    ("GIT_CONFIG=<scratch>/x", "git log", "GIT_CONFIG"), ("GIT_EXTERNAL_DIFF=x", "git diff", "GIT_EXTERNAL_DIFF"),
    ("GIT_EXEC_PATH=<scratch>", "git status", "GIT_EXEC_PATH"), ("GIT_SSH=x", "git fetch origin", "GIT_SSH"),
    ("GIT_SSH_COMMAND=x", "git fetch origin", "GIT_SSH_COMMAND"), ("GIT_ASKPASS=x", "git fetch origin", "GIT_ASKPASS"),
    ("GIT_PROXY_COMMAND=x", "git fetch origin", "GIT_PROXY_COMMAND"), ("GIT_PAGER=x", "git log", "GIT_PAGER"),
    ("GIT_EDITOR=x", "git log", "GIT_EDITOR"), ("GIT_SEQUENCE_EDITOR=x", "git log", "GIT_SEQUENCE_EDITOR"),
    # review of 8161feb838: names git reads a program or a config file from that the first list lacked
    ("SSH_ASKPASS=x", "git fetch origin", "SSH_ASKPASS"), ("VISUAL=x", "git log", "VISUAL"), ("HOME=<scratch>", "git log", "HOME"),
    ("XDG_CONFIG_HOME=<scratch>", "git log", "XDG_CONFIG_HOME"), ("GIT_ALLOW_PROTOCOL=ext", "git fetch origin", "GIT_ALLOW_PROTOCOL"),
)
for _env, _git, _tag in _PREFIX:
    D("A", f"{_env} {_git}", "primary", "A:progenv", "A:progenv:" + _tag)  # from the primary, as a prefix
    D("A", f"export {_env}; {_git}", "primary", "A:progenv", "A:progenv-export")  # an earlier export
    D("A", f"env {_env} {_git}", "primary", "A:progenv", "A:progenv-env")  # env X=... git
    D("A", f"{_env}; {_git}", "primary", "A:progenv", "A:progenv-assign")  # standalone assignments, then the command
    for _cwd in ("nested", "sibling"):  # the primary, named from a worktree
        D("A", f"{_env} {_git.replace('git ', 'git -C <primary> ', 1)}", _cwd, "A:progenv", "A:progenv-C")
    D("A", f"cd <primary> && {_env} {_git}", "nested", "A:progenv", "A:progenv-cd")
    A(f"{_env} {_git}", "nested", "A:progenv-worktree")  # a linked worktree is not the main checkout
    A(f"{_env} {_git}", "sibling", "A:progenv-worktree")
    A(f"{_env} {_git.replace('git ', 'git -C <nested> ', 1)}", "primary", "A:progenv-worktree")  # aimed at a worktree from the primary

# the table's own prefixes, other keys and indexes
for _n in ("GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_7", "GIT_CONFIG_KEY_12"):
    D("A", f"{_n}=x git status", "primary", "A:progenv", "A:progenv-index")
D("A", "git_config_global=x git log", "primary", "A:progenv", "A:progenv-case")

# the exact examples of the bead, through the other target forms
D("A", f"{_FSMON} git -C <primary> status", "scratch", "A:progenv", "A:progenv-C")
D("A", f"cd <primary> && export {_FSMON}; git status", "scratch", "A:progenv", "A:progenv-cd")
D("A", "GIT_CONFIG_GLOBAL=/tmp/x git log", "primary", "A:progenv", "A:progenv-example")
D("A", "GIT_EXTERNAL_DIFF=x git diff", "primary", "A:progenv", "A:progenv-example")
D("A", f"export {_FSMON}; git status", "primary", "A:progenv", "A:progenv-example")
D("A", f"{_FSMON} git status", "primary", "A:progenv", "A:progenv-example")

# unrelated environment, and the names that say who a commit is by, still pass from the primary
for _c in ("LC_ALL=C git status", "TZ=UTC git log -1", "GIT_TERMINAL_PROMPT=0 git status", "GIT_OPTIONAL_LOCKS=0 git status",
           "GIT_AUTHOR_NAME=a git log -1", "export LC_ALL=C; git status", "env LC_ALL=C git status", "GIT_CONFIG_NOSYSTEM=1 git status", "echo $HOME; git status", "git grep EDITOR", "git log --grep=PAGER", "MYPAGER=1 git status"):
    A(_c, "primary", "A:progenv-unrelated")
