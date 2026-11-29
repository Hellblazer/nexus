# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` mode of the subagent git guard, driven as the hook runs (RDR-260 Phase 1, Step 2).

Every case of ``tests/_git_target_cases.py`` runs the real script as a subprocess with a real payload, against real
repositories (a primary with ``develop`` checked out, a linked worktree nested in its directory, a sibling worktree, another
repository, a scratch directory, a symlink to the primary), in the project-target fixture: the primary's tracked
``.nexus/project.json`` says ``subagent_git: "target"``. The non-vacuity test holds the table to the module's own tables: a
verb or flag added to one without a case fails it. The primary's state (HEAD, index, refs, stash, config, worktree list) is
read before the first case and after the last, and a deny never runs the command, so it must not move.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import time

import pytest

from tests import _git_target_cases as C
import _git_target as _GT  # noqa: E402 -- the cases module puts the routing directory on sys.path
import _git_target_gate as _GATE  # noqa: E402
from tests import _git_target_repos as R
from tests.hooks.audience_harness import plain_home

PROJECT_ROOT = pathlib.Path(__file__).parent.parent
ROUTING = PROJECT_ROOT / "conexus" / "hooks" / "scripts" / "routing"
SCRIPT = ROUTING / "subagent_git_write_requires_orchestrator.py"
HARNESS = PROJECT_ROOT / "tests" / "hooks" / "audience_harness.py"
WINDOWS = sys.platform == "win32"
AGENT_ID = "aworker-target-6f59dab8bbb14864"

# A symlink to the primary needs a privilege Windows does not give by default; the rule's realpath step is the same code.
APPLICABLE = [
    c._replace(windows="posix") if "symlink" in c.tags else c for c in C.CASES
]
APPLICABLE = [c for c in APPLICABLE if c.windows in ("both", "windows" if WINDOWS else "posix")]

#: What the table must show, read from the module's own tables where they hold the list.
_T = C.T
REQUIRED: set[str] = {f"row:{r}" for r in ("A", "G", "W", "E", "FAIL", "B1", "B2", "B3", "B4", "B5", "B6", "B7", "C")}
REQUIRED |= {"allow:" + v for v in _T.READ_VERBS}
REQUIRED |= {f"B2:remote:{s}" for s in _T.REMOTE_WRITES} | {f"B2:sparse:{s}" for s in _T.SPARSE_WRITES}
REQUIRED |= {f"B3:{s}" for s in _T.WORKTREE_B3}
REQUIRED |= {f"B5:maintenance:{s}" for s in _T.MAINTENANCE_B5} | {f"B5:stash:{s}" for s in ("pop",)}
REQUIRED |= {f"B6:notes:{s}" for s in _T.NOTES_B6}
REQUIRED |= {f"B7:submodule:{s}" for s in _T.SUBMODULE_B7} | {f"B7:lfs:{s}" for s in _T.LFS_B7}
REQUIRED |= {"B1:" + t for t in (
    "push-force", "branch-D", "reflog", "gc-prune", "prune", "update-ref-d", "filter-branch", "stash-drop", "stash-clear",
    "worktree-remove-force", "config-hooksPath", "config-fsmonitor", "config-sshCommand", "config-include", "config-includeIf",
    "config-global", "config-system", "checkout-path", "checkout-f", "switch-f", "restore", "reset-hard", "rm-f", "stash-push", "clean")}
REQUIRED |= {"B2:" + t for t in ("config-write", "worktree-config-off", "upstream-other")}
REQUIRED |= {"B4:" + t for t in ("branch-d", "branch-m", "branch-f", "checkout-B", "switch-C", "update-ref", "worktree-add-B",
                                 "worktree-add-f", "self-refspec", "fetch-refspec")}
REQUIRED |= {"B5:gc", "B5:repack", "B6:replace", "B6:update-ref-stdin", "B6:symbolic-ref"}
# every cd form of Decision 1's table
REQUIRED |= {"cd:" + t for t in ("no-cd", "&&", ";", "newline", "||true", "||exit", "||return", "&", "|", "subshell", "brace", "if", "chain",
                                 "alone", "dash", "flags", "pushd", "popd", "cdpath", "cdpath-env", "-C", "-C-relative", "-C-chain", "env-C",
                                 "function", "loop", "case")}
REQUIRED |= {"GIT_DIR", "GIT_WORK_TREE", "--git-dir", "--work-tree", "var", "unresolvable", "nonexistent", "symlink", "windows-unquoted", "inside-common"}
# row A's exec-bearing flags, globals and prefixes
REQUIRED |= {"A:exec:" + t for t in ("-c", "--output", "-O", "--upload-pack", "PAGER", "EDITOR", "--config-env", "--exec-path", "-p",
                                      "abbreviation", "--textconv", "--open-files-in-pager", "--ext-diff")}
# row E: every non-benign variable the row names, and every benign one
REQUIRED |= {"E:" + n for n in ("GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_EXEC_PATH", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF", "GIT_PAGER",
                                "GIT_TRACE", "GIT_CONFIG_COUNT", "GH_PAGER")}
REQUIRED |= {"benign:" + n for n in _T.ENV_BENIGN}
# row W: every flag of the list and an abbreviation of each long one
REQUIRED |= {f"W:{v}:{f}" for v, (longs, _s) in _T.W_FLAGS.items() for f in longs}
REQUIRED |= {f"Wabbr:{v}:{f}" for v, (longs, _s) in _T.W_FLAGS.items() for f in longs}
REQUIRED |= {f"W:{v}:-{s}" for v, (_l, shorts) in _T.W_FLAGS.items() for s in shorts}
REQUIRED |= {"W:bundle"}
# row C: every trigger kind
REQUIRED |= {"C:" + t for t in ("bash-c", "sh-c", "zsh-c", "dash-c", "ksh-c", "fish-c", "eval", "pipe-sh", "heredoc", "here-string", "xargs",
                                "find-exec", "parallel", "env-S", "watch", "script", "su", "flock", "wrapped-shell", "expansion-word",
                                "expansion-word-bare", "source", "python-c", "node-e", "perl-e", "ruby-e", "interpreter-heredoc",
                                "ssh-loopback", "unknown-wrapper", "known-false-deny", "trap", "unresolved-expansion", "obfuscated", "dashed",
                                "names-primary", "CLAUDE_PROJECT_DIR", "rebase-exec", "bisect-run", "submodule-foreach", "grep-O",
                                "difftool", "alias", "upload-pack", "ssh-loopback-path", "eval-names-primary", "outer-primary")}
# failure paths
REQUIRED |= {"fail:" + t for t in ("unclosed", "later-line", "git-missing", "git-hangs")}
# the false-denial classes
REQUIRED |= {t for t in ("cwd", "other-repo", "scratch-repo", "push-own", "python-heredoc", "hidden-away", "ssh-other", "gh-worktree",
                         "main-session", "reader", "hidden-no-git", "expansion-resolved", "W-outside", "exec-away", "env-safe",
                         "loop-no-cd", "runner-arg-not-command", "function-no-cd", "case-no-cd", "wrapper-quoted", "ssh-loopback-no-path", "fail-allowed")}
REQUIRED |= {"escape:" + r for r in ("A", "G", "W", "E", "B1", "B2", "B3", "B4", "B5", "B6", "B7", "C", "FAIL")}
REQUIRED |= {"bare", "bare-cwd", "session-common-dir-is-primary", "HOME:prefix", "HOME:hidden", "HOME-not-reassigned", "link:busybox", "link:xargs",
             "link:find-exec", "link:sh-c", "link:python", "link:cp-s", "link:dotdot", "C:expansion-head-relative-C", "expansion-head-assigned-command",
             "C:expansion-head-options", "expansion-head-options-not-primary", "pipe-shape-no-git", "pipe-shape-heredoc-to-file", "pipe-shape-not-primary"}
REQUIRED |= {"C:pipe-shape:" + t for t in ("brace", "if", "xargs", "busybox", "source-stdin", "dot-stdin", "procsub")}
REQUIRED |= {"escape-never", "escape-ruled", "C:pipe-heredoc", "C:pipe-here-string", "C:expansion-word-whole-command", "B4:switch-force-create",
             "physical:-C", "physical:env-C", "physical:--git-dir", "physical:--work-tree", "HOME", "same-command-link", "fail:dubious", "cd-hint",
             "pipe-heredoc-no-git", "pipe-heredoc-not-primary", "physical-picks-the-worktree", "same-command-link-existing-target"}
REQUIRED |= {f"gh-read:{a} {b}" for a, b in sorted(_GT._GH_READ)}
REQUIRED |= {"G:gh pr", "G:gh co", "G:gh repo", "G:gh issue", "G:gh api", "G:gh alias", "G:hub checkout", "G:hub sync", "G:cd"}


if WINDOWS:
    # A hung git needs a stub executable the Windows lookup (a real .exe only) cannot take, and a symlink needs a privilege; the
    # injected-resolver tests (tests/test_git_target_unit.py) cover a git that hangs on every platform.
    REQUIRED -= {"fail:git-hangs", "symlink", "fail:dubious", "physical:-C", "physical:env-C", "physical:--git-dir", "physical:--work-tree", "physical-picks-the-worktree"}


def _expected(c: C.Case) -> "str | None":
    """The expected row. An ``escape-ruled`` case denies, unless Sam's ruling (the module's one switch) lets the escape pass it."""
    return None if "escape-ruled" in c.tags and _GATE.ESCAPE_OVERRIDES_OTHER_ROWS else c.row


def _case_id(i: int, c: C.Case) -> str:
    first = sorted(t for t in c.tags if not t.startswith("row:") and t != "allow")[:1]
    return f"{i:03d}-{c.row or 'allow'}-" + re.sub(r"[^A-Za-z0-9_.:-]", "_", first[0] if first else "x")


PARAMS = [pytest.param(c, id=_case_id(i, c)) for i, c in enumerate(APPLICABLE)]


class World:
    def __init__(self, layout: R.Layout, home: pathlib.Path, root: pathlib.Path) -> None:
        self.layout, self.home, self.root = layout, home, root
        p = layout.primary
        # Git Bash spells a path with forward slashes (an unquoted backslash is an escape there), so a command text does too.
        sp = (lambda q: q.as_posix()) if WINDOWS else str
        self.subs = {
            "<primary>": sp(p), "<nested>": sp(layout.nested), "<sibling>": sp(layout.sibling), "<holder>": sp(layout.holder),
            "<other>": sp(layout.other), "<scratch>": sp(layout.scratch), "<link>": sp(layout.link), "<common>": sp(layout.common),
            "<linknested>": sp(layout.link_nested), "<bare>": sp(layout.bare),
            "<primary-win>": str(p), "<primary-fwd>": p.as_posix(),
            "<primary-msys>": ("/" + p.drive[0].lower() + p.as_posix()[2:]) if p.drive else str(p),
        }
        self.cwds = {"primary": p, "nested": layout.nested, "sibling": layout.sibling, "holder": layout.holder, "other": layout.other,
                     "scratch": layout.scratch, "bare": layout.bare}
        self.empty_path = root / "empty-path"
        self.empty_path.mkdir()
        self.hang_path = root / "hang-path"
        self.hang_path.mkdir()
        stub = self.hang_path / "git"
        stub.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        # a git that refuses every directory the way a repository owned by another user is refused (exit 128, and not "not a
        # git repository")
        self.dubious_path = root / "dubious-path"
        self.dubious_path.mkdir()
        refuse = self.dubious_path / "git"
        refuse.write_text("#!/bin/sh\necho 'fatal: detected dubious ownership in repository at /x' >&2\nexit 128\n", encoding="utf-8")
        refuse.chmod(refuse.stat().st_mode | stat.S_IEXEC)

    def expand(self, text: str) -> str:
        for k, v in self.subs.items():
            text = text.replace(k, v)
        return text

    def payload(self, case: C.Case) -> dict:
        body: dict = {"tool_name": "Bash", "tool_input": {"command": self.expand(case.cmd)}, "cwd": str(self.cwds[case.cwd]),
                      "session_id": "target-test"}
        if case.agent:
            body["agent_id"] = AGENT_ID
            body["agent_type"] = "worker-x"
        return body

    def env(self, case: C.Case) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in ("CDPATH", "CLAUDE_PROJECT_DIR")}
        env["CLAUDE_PROJECT_DIR"] = str(self.layout.primary)
        env["NX_HOOK_PYTHON"] = sys.executable
        env["NX_ROUTING_LOG_PATH"] = str(self.root / "routing.jsonl")
        env.pop("NX_SERVICE_URL", None)
        if case.env == "nogit":
            env["PATH"] = str(self.empty_path)
        elif case.env == "hang":
            env["PATH"] = str(self.hang_path) + os.pathsep + env.get("PATH", "")
        elif case.env == "dubious":
            env["PATH"] = str(self.dubious_path) + os.pathsep + env.get("PATH", "")
        elif case.env == "cdpath":
            env["CDPATH"] = "/tmp"
        return env

    def run(self, case: C.Case) -> "tuple[str | None, str, float]":
        """``(row or None for allow, deny text, seconds)``."""
        t0 = time.monotonic()
        done = subprocess.run(
            [sys.executable, str(HARNESS), str(self.home), str(SCRIPT)], input=json.dumps(self.payload(case)), capture_output=True,
            text=True, encoding="utf-8", timeout=30, env=self.env(case), cwd=str(self.layout.scratch),
        )
        took = time.monotonic() - t0
        assert done.returncode == 0, done.stderr
        if not done.stdout.strip():
            return None, "", took
        out = json.loads(done.stdout)
        hso = out["hookSpecificOutput"]
        if hso.get("permissionDecision") != "deny":
            return None, "", took
        m = re.search(r"target rule \((\w+):", out.get("systemMessage", ""))
        assert m is not None, out
        return m.group(1), hso["permissionDecisionReason"], took


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("git-target")
    layout = R.build(root / "repos", settings={"subagent_git": "target"})
    w = World(layout, pathlib.Path(plain_home(root / "home")), root)
    before = R.state(layout.primary)
    yield w
    after = R.state(layout.primary)
    moved = sorted(k for k in before if before[k] != after[k])
    assert not moved, f"the table moved the primary's {moved}: a deny must run nothing, and an allow runs nothing here either"


@pytest.mark.parametrize("case", PARAMS)
def test_the_case_table_through_the_hook(world: World, case: C.Case) -> None:
    row, text, took = world.run(case)
    expected = _expected(case)
    assert row == expected, f"{case.cmd!r} from {case.cwd}: expected {expected or 'allow'}, got {row or 'allow'} ({text[:200]})"
    if row is not None:
        assert len(text.encode()) <= 400, f"the deny text is over 400 bytes ({len(text.encode())})"
        assert "violation, not a workaround" in text
    if "cd-hint" in case.tags:
        assert "git -C" in text and "&&" in text, "a deny reached through `cd X;` says how to write it so it can be read"
    if case.env == "hang":
        assert took < 5.0, f"the hook took {took:.1f} s: a hung git must end inside the 5-second registration timeout"


def test_the_table_is_not_vacuous() -> None:
    have: set[str] = set()
    for c in APPLICABLE:
        have |= c.tags
    missing = sorted(REQUIRED - have)
    assert not missing, f"cases the tables and the RDR require, with none in the case table: {missing}"
    assert len(PARAMS) == len(APPLICABLE) > 400, "every case of the table is parametrized, none dropped"
    assert len({p.id for p in PARAMS}) == len(PARAMS), "case ids are unique"
    deny = sum(1 for c in APPLICABLE if c.row)
    assert 250 < deny < len(APPLICABLE) - 100, f"{deny} deny cases of {len(APPLICABLE)}: both directions need cases"


def test_the_main_session_is_never_denied(world: World) -> None:
    case = C.Case(None, "git reset --hard && git commit -m x && git push --force", "primary", frozenset(), "", False)
    assert world.run(case)[0] is None
