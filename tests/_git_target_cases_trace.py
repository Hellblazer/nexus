# SPDX-License-Identifier: AGPL-3.0-or-later
"""``GIT_TRACE*`` and ``GIT_REDIRECT_*`` in the subagent git guard's case table (RDR-260, nexus-h0krx.21).

Each of these makes git write a file at the path it is given. Row A places the path the way it places ``--output``: it denies a path
that resolves into the main checkout or cannot be resolved, whatever directory git runs in, and passes a flag, a file descriptor and a
path outside it. ``tests/_git_target_cases.py`` imports this module after its own rows.
"""
from __future__ import annotations

from tests._git_target_cases import A, D

_NAMES = ("GIT_TRACE", "GIT_TRACE2", "GIT_TRACE2_EVENT", "GIT_TRACE2_PERF", "GIT_TRACE_PACKET", "GIT_TRACE_PERFORMANCE", "GIT_TRACE_SETUP",
          "GIT_TRACE_CURL", "GIT_REDIRECT_STDERR", "GIT_REDIRECT_STDOUT")
for _n in _NAMES:
    _t = "A:trace:" + _n
    D("A", f"{_n}=<primary>/t.log git status", "primary", "A:trace", _t)
    D("A", f"export {_n}=<primary>/t.log; git status", "primary", "A:trace", "A:trace-export")
    D("A", f"env {_n}=<primary>/t.log git status", "primary", "A:trace", "A:trace-env")
    D("A", f"{_n}=<primary>/t.log git -C <primary> status", "nested", "A:trace", "A:trace-C")
    D("A", f"{_n}=<primary>/t.log git status", "nested", "A:trace", "A:trace-from-worktree")  # git runs in the worktree and writes the main checkout
    D("A", f"{_n}=<primary>/t.log git status", "sibling", "A:trace", "A:trace-from-worktree")
    D("A", f"{_n}=<common>/t.log git status", "nested", "A:trace", "A:trace-gitdir")
    D("A", f"{_n}=t.log git status", "primary", "A:trace", "A:trace-relative")
    D("A", f"{_n}=$X git status", "primary", "A:trace", "A:trace-unresolved")
    A(f"{_n}=<scratch>/t.log git status", "primary", "A:trace-allow", "A:trace-outside")
    A(f"{_n}=<scratch>/t.log git status", "nested", "A:trace-allow", "A:trace-outside")
    A(f"export {_n}=<scratch>/t.log; git status", "sibling", "A:trace-allow", "A:trace-outside")
    A(f"{_n}=<nested>/t.log git status", "nested", "A:trace-allow", "A:trace-worktree-file")  # a linked worktree is not the main checkout
for _v in ("1", "0", "true", "false", "2", "5", "yes", "no", "off"):
    A(f"GIT_TRACE={_v} git status", "primary", "A:trace-allow", "A:trace-flag")
A("GIT_REDIRECT_STDERR=2>&1 git status", "primary", "A:trace-allow", "A:trace-flag")
A("GIT_TRACE=af_unix:stream:<scratch>/sock git status", "primary", "A:trace-allow", "A:trace-flag")
D("A", "GIT_TRACE=af_unix:<primary>/sock git status", "primary", "A:trace", "A:trace-relative")
D("A", "GIT_REDIRECT_STDERR=+<primary>/e git status", "primary", "A:trace", "A:trace-relative")
