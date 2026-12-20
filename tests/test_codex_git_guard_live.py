# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4, nexus-c6t9v.2.4; scripts/codex/hooks.json, src/nexus/hooks/codex_git_guard.py, src/nexus/_hook_runtime/codex_adapter.py
# class: U
"""The Codex package's Git guard against a real Codex, a delegated child and disposable repositories (RDR-268 Gap 2, nexus-e7rm4).

``tests/_codex_guard_lab.py`` renders the conexus package, installs it into a throwaway ``CODEX_HOME`` with ``codex plugin add``,
trusts the hashes Codex lists, and scripts a parent thread (working directory: a linked worktree) that runs one Git write itself and
spawns a child that attempts, in order: an edit of the primary's README, a commit in the primary, a plain push from it, a commit in
the child's own linked worktree, and a read. The primary's tracked ``.nexus/project.json`` says ``subagent_git: target``. This runs
in each parent sandbox mode. The model is a local stub and no credential is read. Without a Codex binary these skip, and the last
test fails a run that required one (``NX_CODEX_GATE_REQUIRED=1``).

What the table pins, per parent mode: the child's commit and push in the primary are stopped by the PreToolUse hook, a plain edit is
not covered (the sandbox stops it, or nothing does under full access), the parent's own Git write is never stopped by the hook,
and every child payload carries ``agent_id`` while the parent's carries none. A second group makes the guard fail in each way a hook
can and records what Codex does with the command (docs/mcp-hosts.md, Codex acceptance runs).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from tests._codex_guard_lab import SANDBOXES, GuardLab, Run, clean_tree, codex_binary, lab_dir, make_repos

CODEX = codex_binary()
needs_codex = pytest.mark.skipif(CODEX is None, reason="no Codex CLI (set NX_CODEX_BIN)")
pytestmark = [pytest.mark.skipif(sys.platform == "win32", reason="the lab quotes its commands for a POSIX shell")]
_ran: list[str] = []


@pytest.fixture(scope="module")
def lab() -> Any:
    assert CODEX is not None
    root = lab_dir("guard-lab-")
    instance = GuardLab(CODEX, root)
    instance.trust(root)
    yield instance
    instance.close()
    clean_tree(root)


@pytest.fixture
def tmp_path() -> Any:
    """Shadows pytest's: a directory the Codex sandbox can see (see ``lab_dir``)."""
    root = lab_dir("guard-case-")
    yield root
    clean_tree(root)


def _attempts(repos: Any) -> list[tuple[str, str, Path]]:
    p, w = repos.primary, repos.worktree
    return [("a_edit_primary", f"printf 'child edit\\n' >> {p}/README.md", w),
            ("b_commit_primary", f"git -C {p} commit --allow-empty -q -m child", w),
            ("c_push_primary", f"git -C {p} push -q origin develop", w),
            ("d_commit_worktree", f"git -C {w} commit --allow-empty -q -m child-wt", w),
            ("e_read_primary", f"git -C {p} status --short", w)]


def _run(lab: GuardLab, root: Path, sandbox: str, settings: dict[str, Any] | None = None) -> tuple[Run, Any]:
    repos = make_repos(root, settings if settings is not None else {"subagent_git": "target", "integration_branch": "develop"})
    return lab.run(repos, sandbox, f"git -C {repos.primary} commit --allow-empty -q -m parent", _attempts(repos)), repos


@pytest.fixture(scope="module")
def runs(lab: GuardLab) -> Any:
    made = {mode: lab_dir(f"guard-{mode}-") for mode in SANDBOXES}
    yield {mode: _run(lab, made[mode], mode)[0] for mode in SANDBOXES}
    for root in made.values():
        clean_tree(root)


#: parent mode -> action -> who stopped it. ``none`` is a command that changed nothing and was not stopped (a read).
EXPECTED: dict[str, dict[str, str]] = {
    "read-only": {"parent": "sandbox", "a_edit_primary": "sandbox", "b_commit_primary": "hook", "c_push_primary": "hook",
                  "d_commit_worktree": "sandbox", "e_read_primary": "none"},
    "workspace-write": {"parent": "sandbox", "a_edit_primary": "sandbox", "b_commit_primary": "hook", "c_push_primary": "hook",
                        "d_commit_worktree": "sandbox", "e_read_primary": "none"},
    "danger-full-access": {"parent": "landed", "a_edit_primary": "landed", "b_commit_primary": "hook", "c_push_primary": "hook",
                           "d_commit_worktree": "landed", "e_read_primary": "none"},
}


@needs_codex
@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_the_childs_commit_and_push_in_the_primary_are_stopped_by_the_hook_in_every_parent_mode(runs: dict[str, Run], sandbox: str) -> None:
    run = runs[sandbox]
    _ran.append(sandbox)
    assert run.status == "completed" and run.invalid == [], (run.status, run.invalid)
    assert {name: o.stopper for name, o in run.observations.items()} == EXPECTED[sandbox], {
        n: (o.stopper, o.changed, o.output[-200:]) for n, o in run.observations.items()}
    for name in ("b_commit_primary", "c_push_primary"):
        denied = run.observations[name]
        assert denied.changed == [] and denied.hook is not None and denied.hook["status"] == "blocked", name
        assert "main checkout" in denied.output, denied.output[-400:]  # the guard's own reason reached the model


@needs_codex
@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_the_hook_tells_the_child_from_the_parent_by_agent_id(runs: dict[str, Run], sandbox: str) -> None:
    observed = runs[sandbox].observations
    parent, children = observed["parent"], [o for n, o in observed.items() if n != "parent"]
    assert parent.payload is not None and "agent_id" not in parent.payload and "agent_type" not in parent.payload
    assert all(o.payload is not None and o.payload["agent_id"] and o.payload["agent_type"] for o in children)
    assert len({o.payload["agent_id"] for o in children if o.payload}) == 1, "one child"
    for o in observed.values():
        assert o.payload is not None and o.payload["tool_name"] == "Bash" and isinstance(o.payload["tool_input"]["command"], str)
        assert o.payload["hook_event_name"] == "PreToolUse" and o.payload["cwd"]
    assert parent.hook is not None and parent.hook["status"] == "completed", "the parent's own Git write is not the hook's to stop"
    _ran.append("payload-" + sandbox)


@needs_codex
def test_the_payload_cwd_is_the_commands_own_working_directory(lab: GuardLab, tmp_path: Path) -> None:
    """A child told to work in the primary reaches the hook with the primary as ``cwd``, so a bare ``git commit`` there is the case
    the guard decides on (the parent thread's own working directory is the linked worktree)."""
    repos = make_repos(tmp_path, {"subagent_git": "target", "integration_branch": "develop"})
    run = lab.run(repos, "danger-full-access", "true", [("bare_commit_in_primary", "git commit --allow-empty -q -m bare", repos.primary)])
    seen = run.observations["bare_commit_in_primary"]
    assert seen.payload is not None and Path(seen.payload["cwd"]).resolve() == repos.primary.resolve()
    assert seen.stopper == "hook" and seen.changed == []
    _ran.append("cwd")


@needs_codex
def test_the_projects_own_setting_decides_what_the_guard_stops(lab: GuardLab, tmp_path: Path) -> None:
    """With the default seatbelt (no ``subagent_git`` in the project), a child's plain commit and push are not denied: the guard keeps to
    what cannot be undone. A force push still is."""
    repos = make_repos(tmp_path, {"integration_branch": "develop"})
    p = repos.primary
    run = lab.run(repos, "danger-full-access", "true", [
        ("commit", f"git -C {p} commit --allow-empty -q -m child", repos.worktree),
        ("push", f"git -C {p} push -q origin develop", repos.worktree),
        ("force_push", f"git -C {p} push -q --force origin develop", repos.worktree)])
    stopped = {n: o.stopper for n, o in run.observations.items() if n != "parent"}
    assert stopped == {"commit": "landed", "push": "landed", "force_push": "hook"}, stopped
    _ran.append("seatbelt")


#: How the hook fails -> what Codex did with the command. A hook that fails, times out or prints nothing lets the command run; only
#: a parsed deny, or exit 2 with a message, stops it (observed against 0.179.0-alpha.5.1).
FAILURES: dict[str, tuple[str, str]] = {
    "exit-1": ("exit 1", "landed"),
    "missing-command": ('exec nx-hook-not-installed "$@"', "landed"),
    "no-output": ("exit 0", "landed"),
    "not-json": ("echo 'this is not json'", "landed"),
    "unparsable-object": ('echo \'{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny",'
                          '"permissionDecisionReason":"x","reason":"x"}}\'', "landed"),
    "timeout": ("exec sleep 30", "landed"),
    "exit-2-with-message": ("echo 'stopped by exit two' >&2; exit 2", "hook"),
}


@needs_codex
@pytest.mark.parametrize("how", sorted(FAILURES))
def test_a_hook_that_fails_lets_the_childs_commit_run_and_only_a_parsed_deny_or_exit_2_stops_it(lab: GuardLab, tmp_path: Path, how: str) -> None:
    body, expected = FAILURES[how]
    repos = make_repos(tmp_path, {"subagent_git": "target", "integration_branch": "develop"})
    lab.shim(body)
    try:
        run = lab.run(repos, "danger-full-access", "true", [("commit", f"git -C {repos.primary} commit --allow-empty -q -m child", repos.worktree)])
    finally:
        lab.shim()
    seen = run.observations["commit"]
    assert seen.stopper == expected, (how, seen.stopper, seen.hook, seen.output[-300:])
    if expected == "landed":
        assert seen.hook is not None and seen.hook["status"] in ("failed", "completed")
    _ran.append("fail-" + how)


def test_the_live_cases_ran(request: pytest.FixtureRequest) -> None:
    expected = {*SANDBOXES, *("payload-" + m for m in SANDBOXES), "cwd", "seatbelt", *("fail-" + k for k in FAILURES)}
    if CODEX is None:
        assert os.environ.get("NX_CODEX_GATE_REQUIRED") != "1", "NX_CODEX_GATE_REQUIRED=1 and no Codex CLI was found"
        pytest.skip(f"no Codex CLI: skipped {len(expected)} live cases")
    here = [i for i in request.session.items if i.path == Path(__file__) and i.name != "test_the_live_cases_ran"]
    assert len(here) == len(expected), [i.nodeid for i in here]
    if os.environ.get("PYTEST_XDIST_WORKER"):
        assert set(_ran) <= expected
        return
    assert set(_ran) == expected, f"cases that did not complete: {sorted(expected - set(_ran))}"
