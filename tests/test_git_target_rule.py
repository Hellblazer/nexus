# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` mode of the subagent git guard (the seatbelt and row A), driven as the hook runs (RDR-260 Phase 1).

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
REQUIRED: set[str] = {f"row:{r}" for r in ("A", "S", "FAIL")}
REQUIRED |= {"allow:" + v for v in _T.READ_VERBS}
REQUIRED |= {"new-repo:" + t for t in ("scratch-from-primary", "from-primary", "into-primary", "elsewhere", "source-read", "redirected")}
REQUIRED |= {f"new-repo:flag:{v}:{f}" for v, s in _T._NEW_REPO.items() for f in s.long}
REQUIRED |= {"S:" + t for t in (
    "push-force", "branch-D", "reflog", "gc-prune", "prune", "update-ref-d", "filter-branch", "stash-drop", "stash-clear",
    "worktree-remove-force", "config-hooksPath", "config-fsmonitor", "config-sshCommand", "config-include", "config-includeIf",
    "config-global", "config-system", "checkout-path", "checkout-f", "switch-f", "restore", "reset-hard", "rm-f", "stash-push", "clean")}
# every cd form of Decision 1's table
REQUIRED |= {"cd:" + t for t in ("no-cd", "&&", ";", "newline", "||true", "||exit", "||return", "&", "|", "subshell", "brace", "if", "chain",
                                 "alone", "dash", "flags", "pushd", "popd", "cdpath", "cdpath-env", "-C", "-C-relative", "-C-chain", "env-C",
                                 "function", "loop", "case")}
REQUIRED |= {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_INDEX_FILE-away", "--git-dir", "--work-tree", "var", "unresolvable", "nonexistent",
             "symlink", "windows-unquoted", "inside-common"}
# row A's exec-bearing flags, globals and prefixes
REQUIRED |= {"A:exec:" + t for t in ("-c", "--output", "-O", "--upload-pack", "PAGER", "EDITOR", "--config-env", "--exec-path", "-p",
                                      "abbreviation", "--textconv", "--open-files-in-pager", "--ext-diff")}
REQUIRED |= {"A:exec-form"}
REQUIRED |= {"A:progenv:" + n for n in sorted((_T.PROGRAM_ENV | {"GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"}) - {"PAGER", "EDITOR"})}  # nexus-h0krx.21
REQUIRED |= {"A:hidenv:" + t for t in ("source-dot", "source", "eval", "indirect-export", "indirect-env", "indirect-declare", "indirect-quoted", "indirect-env-a",
                                       "env-S", "env-split-string", "set-k", "set-a", "printf-v", "read", "colon-default", "for", "let", "mapfile", "getopts",
                                       "declare-n", "bare-export", "ansi-c", "ext", "env-splice", "attached-S-home", "attached-S-bare", "attached-S-cluster",
                                       "attached-S-gitdir", "scan-false-deny", "nameref-declare", "nameref-typeset", "nameref-local", "nameref-indirect")}
REQUIRED |= {"A:hidenv", "A:hidenv-C", "A:hidenv-cd", "A:hidenv-worktree", "A:hidenv-unrelated", "A:trace-allow", "A:trace-outside", "A:trace-flag",
             "A:trace-relative", "A:trace-unresolved", "A:trace-from-worktree", "A:trace-worktree-file"}
REQUIRED |= {"A:trace:" + n for n in ("GIT_TRACE", "GIT_TRACE2", "GIT_TRACE2_EVENT", "GIT_TRACE2_PERF", "GIT_TRACE_PACKET", "GIT_TRACE_PERFORMANCE",
                                      "GIT_TRACE_SETUP", "GIT_TRACE_CURL", "GIT_REDIRECT_STDERR", "GIT_REDIRECT_STDOUT")}
REQUIRED |= {"A:progenv-" + t for t in ("export", "env", "assign", "C", "cd", "worktree", "unrelated", "index", "case", "example")}
# failure paths
REQUIRED |= {"fail:" + t for t in ("unclosed", "later-line", "git-missing", "git-hangs")}
# the false-denial classes
REQUIRED |= {t for t in ("cwd", "other-repo", "scratch-repo", "push-own", "main-session", "reader", "wrapper-quoted", "fail-allowed",
                         "loop-no-cd", "function-no-cd", "case-no-cd")}
REQUIRED |= {"escape:" + r for r in ("A", "S", "FAIL")}
REQUIRED |= {"bare", "bare-cwd", "session-common-dir-is-primary", "HOME:prefix", "link:busybox", "link:xargs", "link:find-exec", "link:sh-c",
             "link:python", "link:cp-s", "link:dotdot", "expansion-head-assigned-command"}
REQUIRED |= {"escape-never", "escape-ruled", "physical:-C", "physical:env-C", "physical:--git-dir", "physical:--work-tree", "HOME",
             "same-command-link", "fail:dubious", "physical-picks-the-worktree", "same-command-link-existing-target"}


# round 4 (nexus-h0krx.4): text the reader cannot follow is denied when it holds a git word
REQUIRED |= {"r4:" + t for t in ("alias", "trap", "command-word", "word-split", "cluster-o", "wrapper-cluster", "core-worktree")}
REQUIRED |= {"r5:" + t for t in ("quoted-git", "command-word", "not-a-command-word", "assembled-git")}  # round 5: a quote-split git word, `[[` as an argument
REQUIRED |= {"h14:array-word", "h14:array-word-primary", "h14:array-control", "h15:subst-flag", "h15:subst-flag-primary", "h15:subst-control",
             "h16:moves-dir", "h16:chdir-model", "h16:after-git", "h16:alone", "h17:sudo-dir", "h17:sudo-control", "h18:option-after-word",
             "h18:option-control"}  # nexus-h0krx.14 to .18: words the reader took for something else
REQUIRED |= {"r6:known-start", "r6:known-start-control", "r6:name-after-dash", "r6:name-changed-unseen", "r6:not-a-heredoc", "r6:heredoc-body", "r6:valued-n", "r6:marker-byte", "h14:array-spelling", "h14:unknown-control", "h14:unknown-quoted", "h15:brace-and-ansi", "h15:data-list-control", "h15:data-list-edge",
             "h15:data-list-shadowed", "h15:exempt-verb", "h15:exempt-verb-primary", "h15:process-substitution", "h15:quoted-after-equals",
             "h15:subst-names-a-flag", "h15:subst-splits", "h17:env-split", "h17:prefix", "h17:prefix-control", "h18:command-word",
             "h18:command-word-control"}  # the fix round for the two reviews of ab7a19d85d


if WINDOWS:
    # A hung git needs a stub executable the Windows lookup (a real .exe only) cannot take, and a symlink needs a privilege; the
    # injected-resolver tests (tests/test_git_target_unit.py) cover a git that hangs on every platform.
    REQUIRED -= {"fail:git-hangs", "symlink", "fail:dubious", "physical:-C", "physical:env-C", "physical:--git-dir", "physical:--work-tree", "physical-picks-the-worktree"}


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
            "<primary-name>": p.name,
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


FLAG_TEXT = "a word the shell fills in may be an --output flag"


@pytest.mark.parametrize("case", PARAMS)
def test_the_case_table_through_the_hook(world: World, case: C.Case) -> None:
    row, text, took = world.run(case)
    expected = case.row  # an ``escape-ruled`` case denies too: no escape under target (Sam, 2026-11-30)
    assert row == expected, f"{case.cmd!r} from {case.cwd}: expected {expected or 'allow'}, got {row or 'allow'} ({text[:200]})"
    if row is not None:
        assert len(text.encode()) <= 400, f"the deny text is over 400 bytes ({len(text.encode())})"
        assert "violation, not a workaround" in text
    if row is not None:  # every row, the failure path included, says to stop and hand back and never to reword and try again
        low = text.lower()
        assert "stop and hand back" in low, f"{row}: {text}"
        assert not any(w in low for w in ("rephrase", "run it again", "spell it", "try again")), f"{row}: {text}"
    if row == "A" and FLAG_TEXT in text:  # a word the shell fills in may be a flag: the fix is to write the flag out, and git -C would not help (nexus-h0krx.14)
        assert "main checkout" in text and "putting -- before the word" in text and "do not reroute" in text.lower(), text
        assert "reword" not in text.lower() and " it." not in text.split("Change the command")[1].split("for anything else")[0], "the fix is named once, and the word is not called 'it'"
        assert "git -C" not in text and "&&" not in text, "the cd advice is not the fix for a word the shell fills in"
    elif row == "A":
        assert "main checkout" in text and ("not a linked worktree" in text or "lost in a subagent" in text), "row A says its target counts as a main checkout, not a linked worktree"
        assert "do not reword or reroute" in text.lower(), "row A says not to reword or reroute, as the failure path does"
        assert "use && after cd or git -C" in text or "lost in a subagent" in text, "row A names the fix for a cd that was not chained (nexus-h0krx.7), or says a cd from an earlier call is not kept (nexus-h0krx.22)"
    if case.env == "hang":
        assert took < 5.0, f"the hook took {took:.1f} s: a hung git must end inside the 5-second registration timeout"


def test_the_table_is_not_vacuous() -> None:
    have: set[str] = set()
    for c in APPLICABLE:
        have |= c.tags
    missing = sorted(REQUIRED - have)
    assert not missing, f"cases the tables and the RDR require, with none in the case table: {missing}"
    assert len(PARAMS) == len(APPLICABLE) > 250, "every case of the table is parametrized, none dropped"
    assert len({p.id for p in PARAMS}) == len(PARAMS), "case ids are unique"
    deny = sum(1 for c in APPLICABLE if c.row)
    assert 150 < deny < len(APPLICABLE) - 60, f"{deny} deny cases of {len(APPLICABLE)}: both directions need cases"


def test_row_a_leaves_room_for_the_forced_strict_clause(tmp_path: pathlib.Path) -> None:
    """A project settings file that cannot be read forces ``strict``; the gate appends ``the full guard applies because <file>
    could not be read`` only when 40 or more bytes of the 400-byte cap are left (RDR-259 Decision 4, RDR-260). Row A's own
    text, with a full-length clipped target, must leave that room, so the clause is not silently dropped."""
    layout = R.build(tmp_path / "repos")  # no settings file is committed
    (layout.primary / ".nexus").mkdir()
    (layout.primary / ".nexus" / "project.json").write_text("{not json", encoding="utf-8")
    w = World(layout, pathlib.Path(plain_home(tmp_path / "home")), tmp_path)
    for cmd in ("git commit -m x", "git -c core.fsmonitor=touch status", "GIT_CONFIG_PARAMETERS=x git log", "git -C <primary> commit -m x"):
        case = C.Case("A", w.expand(cmd), "primary", frozenset(), "", True)  # a bare verb, and a reason in brackets of 16 or more characters
        row, text, _ = w.run(case)
        assert row == "A", (row, text)
        assert len(text.encode()) <= 400, len(text.encode())
        assert "the full guard applies because" in text, f"row A's text left no room for the forced-strict clause ({cmd}): {text}"


def test_the_main_session_is_never_denied(world: World) -> None:
    case = C.Case(None, "git reset --hard && git commit -m x && git push --force", "primary", frozenset(), "", False)
    assert world.run(case)[0] is None
