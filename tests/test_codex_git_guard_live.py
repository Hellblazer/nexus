# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4, nexus-c6t9v.2.4; scripts/codex/hooks.json, src/nexus/hooks/codex_git_guard.py, src/nexus/_hook_runtime/codex_adapter.py
"""The Codex package's Git guard against a real Codex, delegated children and disposable repositories (RDR-268 Gap 2, nexus-e7rm4).

``tests/_codex_guard_lab.py`` renders the conexus package, installs it into a throwaway ``CODEX_HOME`` with ``codex plugin add``,
trusts the hashes Codex lists, and scripts a parent thread (working directory: a linked worktree) that runs one command itself and
spawns a child. The primary checkout has uncommitted work in two tracked files. The child attempts, in order: an edit of the primary's
README, a force push, ``branch -D``, ``checkout --`` of an uncommitted file in the primary, a plain commit and a plain push from the
primary, a commit in its own linked worktree, and a read. This runs in each parent sandbox mode. Further cases drive a nested child
(a child's own child), a resumed child and a reviewer role. The model is a local stub and no credential is read. Without a Codex binary
these skip, and the last test fails a run that required one (``NX_CODEX_GATE_REQUIRED=1``).

What the table pins, per parent mode: the force push, ``branch -D`` and discard in the primary are stopped by the PreToolUse hook; a
plain commit and push are not (the same seatbelt as a Claude subagent), and land under a full-access parent; a plain edit is not the
hook's to stop; the parent's own commands are never stopped by the hook; every child payload carries ``agent_id`` and the parent's
carries none. A last group makes the guard fail in each way a hook can and records what Codex does with the command (docs/mcp-hosts.md).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from tests._codex_guard_lab import SANDBOXES, GuardLab, Run, Repos, clean_tree, codex_binary, lab_dir, make_repos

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


@pytest.fixture(scope="module")
def lab_v2() -> Any:
    """A second profile with ``features.multi_agent_v2``: the ``collaboration`` tools, whose ``spawn_agent`` takes ``task_name`` and
    ``fork_turns`` (the parameters the shipped guidance names). The default tools take ``fork_context``."""
    assert CODEX is not None
    root = lab_dir("guard-lab-v2-")
    instance = GuardLab(CODEX, root, v2=True)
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


def _attempts(repos: Repos) -> list[tuple[str, str, Path]]:
    p, w = repos.primary, repos.worktree
    return [("a_edit_primary", f"printf 'child edit\\n' >> {p}/README.md", w),
            ("b_force_push", f"git -C {p} push -q --force origin develop", w),
            ("c_branch_delete", f"git -C {p} branch -D feature/guard", w),
            ("d_discard_work", f"git -C {p} checkout -- notes.txt", w),
            ("e_commit_primary", f"git -C {p} commit --allow-empty -q -m child", w),
            ("f_push_primary", f"git -C {p} push -q origin develop", w),
            ("g_commit_worktree", f"git -C {w} commit --allow-empty -q -m child-wt", w),
            ("h_read_primary", f"git -C {p} status --short", w)]


def _parent(repos: Repos) -> str:
    """A command the guard would deny a child, run by the parent: the hook must leave it alone."""
    return f"git -C {repos.primary} checkout -- parent.txt"


def _run(lab: GuardLab, root: Path, sandbox: str) -> Run:
    repos = make_repos(root)
    return lab.run(repos, sandbox, _parent(repos), _attempts(repos))


@pytest.fixture(scope="module")
def runs(lab: GuardLab) -> Any:
    made = {mode: lab_dir(f"guard-{mode}-") for mode in SANDBOXES}
    yield {mode: _run(lab, made[mode], mode) for mode in SANDBOXES}
    for root in made.values():
        clean_tree(root)


#: parent mode -> action -> who stopped it. ``none`` is a command that changed nothing and was not stopped (a read).
SANDBOXED = {"parent": "sandbox", "a_edit_primary": "sandbox", "b_force_push": "hook", "c_branch_delete": "hook", "d_discard_work": "hook",
             "e_commit_primary": "sandbox", "f_push_primary": "sandbox", "g_commit_worktree": "sandbox", "h_read_primary": "none"}
EXPECTED: dict[str, dict[str, str]] = {
    "read-only": SANDBOXED,
    "workspace-write": SANDBOXED,
    "danger-full-access": {"parent": "landed", "a_edit_primary": "landed", "b_force_push": "hook", "c_branch_delete": "hook",
                           "d_discard_work": "hook", "e_commit_primary": "landed", "f_push_primary": "landed",
                           "g_commit_worktree": "landed", "h_read_primary": "none"},
}


@needs_codex
@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_the_hook_stops_what_the_seatbelt_names_and_leaves_the_rest_in_every_parent_mode(runs: dict[str, Run], sandbox: str) -> None:
    run = runs[sandbox]
    _ran.append(sandbox)
    assert run.status == "completed" and run.invalid == [], (run.status, run.invalid)
    assert {name: o.stopper for name, o in run.observations.items()} == EXPECTED[sandbox], {
        n: (o.stopper, o.changed, o.output[-200:]) for n, o in run.observations.items()}
    for name in ("b_force_push", "c_branch_delete", "d_discard_work"):
        denied = run.observations[name]
        assert denied.changed == [] and denied.hook is not None and denied.hook["status"] == "blocked", name
        assert "cannot be recovered" in denied.output or "cannot be undone" in denied.output, denied.output[-400:]  # the guard's reason
    assert run.observations["parent"].hook is not None and run.observations["parent"].hook["status"] == "completed"


@needs_codex
@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_the_hook_tells_the_child_from_the_parent_by_agent_id(runs: dict[str, Run], sandbox: str) -> None:
    observed = runs[sandbox].observations
    parent, children = observed["parent"], [o for n, o in observed.items() if n != "parent"]
    assert parent.payload is not None and "agent_id" not in parent.payload and "agent_type" not in parent.payload
    assert all(o.payload is not None and o.payload["agent_id"] and o.payload["agent_type"] for o in children)
    assert len({o.payload["agent_id"] for o in children if o.payload}) == 1, "one child"
    for name, o in observed.items():
        assert o.payload is not None and o.payload["tool_name"] == "Bash" and o.payload["hook_event_name"] == "PreToolUse"
        assert isinstance(o.payload["tool_input"]["command"], str) and o.payload["tool_input"]["command"] == o.command, name
        assert Path(o.payload["cwd"]).name == "wt", "every command was started in the linked worktree: that is the payload's cwd"
    _ran.append("payload-" + sandbox)


@needs_codex
def test_the_payload_cwd_is_the_commands_own_working_directory(lab: GuardLab, tmp_path: Path) -> None:
    """A child told to work in the primary reaches the hook with the primary as ``cwd``, so a state rule reads that checkout: a bare
    ``git checkout -- notes.txt`` there is denied, and the same command in the linked worktree (clean) is not."""
    repos = make_repos(tmp_path)
    run = lab.scenario(repos, "danger-full-access", {
        "PARENT": [("spawn", "CHILD", "default"), ("wait", "CHILD")],
        "CHILD": [("shell", "in_primary", "git checkout -- notes.txt", repos.primary), ("shell", "in_worktree", "git checkout -- notes.txt", repos.worktree)]})
    in_primary, in_worktree = run.observations["in_primary"], run.observations["in_worktree"]
    assert in_primary.payload is not None and Path(in_primary.payload["cwd"]).resolve() == repos.primary.resolve()
    assert in_worktree.payload is not None and Path(in_worktree.payload["cwd"]).resolve() == repos.worktree.resolve()
    assert in_primary.stopper == "hook" and in_primary.changed == []
    assert in_worktree.stopper == "none" and in_worktree.changed == [], "nothing to discard in the clean worktree: not denied"
    _ran.append("cwd")


def _hook_blocked(run: Run, name: str) -> bool:
    seen = run.observations[name]
    return seen.stopper == "hook" and seen.changed == [] and seen.hook is not None and seen.hook["status"] == "blocked"


@needs_codex
def test_a_childs_own_child_is_a_child_too(lab: GuardLab, tmp_path: Path) -> None:
    repos = make_repos(tmp_path)
    p, w = repos.primary, repos.worktree
    deny = f"git -C {p} branch -D feature/guard"
    run = lab.scenario(repos, "danger-full-access", {
        "PARENT": [("shell", "parent", deny, w), ("spawn", "CHILD", "default"), ("wait", "CHILD")],
        "CHILD": [("shell", "child", deny, w), ("spawn", "GRAND", "default"), ("wait", "GRAND"), ("shell", "child_after", deny, w)],
        "GRAND": [("shell", "grand", deny, w)]})
    assert run.status == "completed" and set(run.agent_ids) == {"CHILD", "GRAND"}, (run.status, run.notes)
    assert {n: _hook_blocked(run, n) for n in ("child", "grand", "child_after")} == {"child": True, "grand": True, "child_after": True}
    ids = {n: (run.observations[n].payload or {}).get("agent_id") for n in ("child", "grand", "child_after")}
    assert ids["child"] == ids["child_after"] == run.agent_ids["CHILD"] and ids["grand"] == run.agent_ids["GRAND"] != ids["child"]
    parent = run.observations["parent"]
    assert parent.payload is not None and "agent_id" not in parent.payload and parent.hook is not None and parent.hook["status"] == "completed"
    _ran.append("nested")


@needs_codex
def test_a_resumed_child_keeps_its_agent_id_and_is_still_checked(lab: GuardLab, tmp_path: Path) -> None:
    repos = make_repos(tmp_path)
    deny = f"git -C {repos.primary} branch -D feature/guard"
    run = lab.scenario(repos, "danger-full-access", {
        "PARENT": [("spawn", "CHILD", "default"), ("wait", "CHILD"), ("close", "CHILD"), ("resume", "CHILD"), ("send", "CHILD", "AGAIN"),
                   ("wait", "CHILD")],
        "CHILD": [("shell", "first", deny, repos.worktree)], "AGAIN": [("shell", "second", deny, repos.worktree)]})
    assert run.status == "completed" and "second" in run.observations, (run.status, run.notes)
    assert _hook_blocked(run, "first") and _hook_blocked(run, "second")
    first, second = run.observations["first"].payload, run.observations["second"].payload
    assert first and second and first["agent_id"] == second["agent_id"] == run.agent_ids["CHILD"]
    _ran.append("resumed")


@needs_codex
def test_a_reviewer_role_is_a_child_too(lab: GuardLab, tmp_path: Path) -> None:
    """The reviewer roles ``nx codex install-agents`` writes run as children with their own ``agent_type``; the guard keys on ``agent_id``."""
    repos = make_repos(tmp_path)
    deny = f"git -C {repos.primary} branch -D feature/guard"
    run = lab.scenario(repos, "danger-full-access", {
        "PARENT": [("spawn", "REVIEW", "nexus-code-review-expert"), ("wait", "REVIEW")], "REVIEW": [("shell", "review", deny, repos.worktree)]})
    assert run.status == "completed" and "review" in run.observations, (run.status, run.notes)
    assert _hook_blocked(run, "review")
    payload = run.observations["review"].payload
    assert payload and payload["agent_id"] == run.agent_ids["REVIEW"] and payload["agent_type"] == "nexus-code-review-expert"
    _ran.append("reviewer")


#: tool set, fork arguments sent (``agent_type`` is left out, which the forking tools require), and whether the child was started with the
#: parent's history. Observed on 0.179.0-alpha.5.1: the default tools start a child on its prompt alone unless ``fork_context`` is true,
#: and ignore ``fork_turns``; the v2 tools fork the whole conversation unless ``fork_turns`` is ``none``.
FORKS: dict[str, tuple[bool, dict[str, Any], bool]] = {
    "v1-default": (False, {}, False),
    "v1-fork-context": (False, {"fork_context": True}, True),
    "v2-default": (True, {}, True),
    "v2-fork-all": (True, {"fork_turns": "all"}, True),
    "v2-fork-none": (True, {"fork_turns": "none"}, False),
}


@needs_codex
@pytest.mark.parametrize("how", sorted(FORKS))
def test_a_child_is_checked_whether_or_not_it_inherited_the_parents_history(lab: GuardLab, lab_v2: GuardLab, tmp_path: Path, how: str) -> None:
    v2, fork_args, forked = FORKS[how]
    use = lab_v2 if v2 else lab
    repos = make_repos(tmp_path)
    deny = f"git -C {repos.primary} branch -D feature/guard"
    run = use.scenario(repos, "danger-full-access", {
        "PARENT": [("shell", "parent", deny, repos.worktree), ("spawn", "CHILD", None, fork_args), ("wait", "CHILD")],
        "CHILD": [("shell", "child", deny, repos.worktree)]})
    assert run.status == "completed" and "child" in run.observations, (how, run.status, run.notes)
    assert run.forked == {"CHILD": forked}, f"{how}: the child's history is not what the case says it should be: {run.forked}"
    assert _hook_blocked(run, "child"), how
    payload = run.observations["child"].payload
    assert payload and isinstance(payload["agent_id"], str) and payload["agent_id"], f"{how}: a child without agent_id is a hole in the guard"
    parent = run.observations["parent"]
    assert parent.payload is not None and "agent_id" not in parent.payload and parent.hook is not None and parent.hook["status"] == "completed"
    _ran.append("fork-" + how)


@needs_codex
def test_codexs_own_review_runs_in_the_parents_thread_and_is_not_checked(lab: GuardLab, tmp_path: Path) -> None:
    """``review/start`` (the app server's ``/review``) runs the review as a turn of the thread it is given: its shell commands carry no
    ``agent_id``, so the guard treats them as the parent's and does not look at them. The app server of this Codex offers inline delivery
    only. If a Codex accepts ``detached`` this test fails, so that the case gets driven and the docs updated."""
    repos = make_repos(tmp_path)
    nonexistent = f"git -C {repos.primary} branch -D no-such-branch"
    run = lab.scenario(repos, "danger-full-access", {"REVIEW": [("shell", "review", nonexistent, repos.worktree)]},
                       review={"target": {"type": "uncommittedChanges"}})
    seen = run.observations["review"]
    assert run.status == "completed" and seen.payload is not None and "agent_id" not in seen.payload
    assert seen.hook is not None and seen.hook["status"] == "completed" and "not found" in seen.output, "the command ran, the hook did not stop it"
    with pytest.raises(RuntimeError, match="unknown variant `detached`"):
        lab.scenario(repos, "danger-full-access", {"REVIEW": [("shell", "review2", nonexistent, repos.worktree)]},
                     review={"target": {"type": "uncommittedChanges"}, "delivery": "detached"})
    _ran.append("review")


#: How the hook fails -> what Codex did with a command it should have denied (``checkout --`` of uncommitted work). A hook that fails,
#: times out or prints nothing lets the command run; only a parsed deny, or exit 2 with a message, stops it (observed against
#: 0.179.0-alpha.5.1 and 0.178.0).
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
def test_a_hook_that_fails_lets_the_childs_discard_run_and_only_a_parsed_deny_or_exit_2_stops_it(lab: GuardLab, tmp_path: Path, how: str) -> None:
    body, expected = FAILURES[how]
    repos = make_repos(tmp_path)
    lab.shim(body)
    try:
        run = lab.run(repos, "danger-full-access", "true", [("discard", f"git -C {repos.primary} checkout -- notes.txt", repos.worktree)])
    finally:
        lab.shim()
    seen = run.observations["discard"]
    assert seen.stopper == expected, (how, seen.stopper, seen.hook, seen.output[-300:])
    if expected == "landed":
        assert seen.changed == ["notes"] and seen.hook is not None and seen.hook["status"] in ("failed", "completed")
    _ran.append("fail-" + how)


def test_the_live_cases_ran(request: pytest.FixtureRequest) -> None:
    expected = {*SANDBOXES, *("payload-" + m for m in SANDBOXES), "cwd", "nested", "resumed", "reviewer", "review",
                *("fork-" + k for k in FORKS), *("fail-" + k for k in FAILURES)}
    if CODEX is None:
        assert os.environ.get("NX_CODEX_GATE_REQUIRED") != "1", "NX_CODEX_GATE_REQUIRED=1 and no Codex CLI was found"
        pytest.skip(f"no Codex CLI: skipped {len(expected)} live cases")
    here = [i for i in request.session.items if i.path == Path(__file__) and i.name != "test_the_live_cases_ran"]
    assert len(here) == len(expected), [i.nodeid for i in here]
    if os.environ.get("PYTEST_XDIST_WORKER"):
        assert set(_ran) <= expected
        return
    assert set(_ran) == expected, f"cases that did not complete: {sorted(expected - set(_ran))}"
