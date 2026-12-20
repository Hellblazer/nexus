# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4; src/nexus/hooks/codex_git_guard.py, scripts/codex/hooks.json, src/nexus/_hook_runtime/codex_adapter.py
"""The subagent Git guard under Codex, without a Codex binary (RDR-268 Gap 2, nexus-e7rm4).

The input is a PreToolUse payload as Codex 0.179.0-alpha.5.1 sent it for a delegated child's shell call
(tests/fixtures/codex_hooks/pre_tool_use_child_bash.captured.json: ``agent_id``, ``agent_type``, ``tool_name`` ``Bash``,
``tool_input.command``, and ``cwd`` that is the command's own working directory). The rule script is the Claude plugin's, run by
the verb unchanged against real repositories (tests/_git_target_repos.py) with the account home pointed at a bare directory, so a
developer's own settings cannot move a verdict. Every answer goes through the adapter and the port of Codex's parser
(tests/_codex_hook_oracle.py), and ``tests/test_codex_git_guard_live.py`` runs the real binary against the same answers.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from nexus._hook_runtime.codex_adapter import adapt_stdout
from nexus.hooks import codex_git_guard as guard
from tests import _git_target_repos as R
from tests._codex_hook_oracle import parser_verdict
from tests.hooks.audience_harness import plain_home

ROOT = Path(__file__).resolve().parents[2]
CAPTURED = json.loads((ROOT / "tests/fixtures/codex_hooks/pre_tool_use_child_bash.captured.json").read_text(encoding="utf-8"))
HARNESS = ROOT / "tests/hooks/audience_harness.py"
G1 = ROOT / "tests/fixtures/hal_git_policy_hook.py"
CODEX_HOOKS = ROOT / "scripts/codex/hooks.json"


def payload(command: str, cwd: Path, *, child: bool = True, tool: str = "Bash") -> dict[str, Any]:
    body = {**CAPTURED, "cwd": str(cwd), "tool_name": tool, "tool_input": {"command": command}}
    if not child:
        body.pop("agent_id"), body.pop("agent_type")
    return body


class World:
    """One layout per project mode, and a verb whose rule script runs under the harness (account home: no settings file)."""

    def __init__(self, root: Path, mode: str) -> None:
        self.layout = R.build(root / "repos", settings={"subagent_git": mode})
        self.home = Path(plain_home(root / "home"))
        self.log = root / "routing.jsonl"

    def command(self, script: Path) -> list[str]:
        return [sys.executable, str(HARNESS), str(self.home), str(script)]


def worlds(tmp_path_factory: pytest.TempPathFactory, mode: str) -> World:
    return World(tmp_path_factory.mktemp(f"guard-{mode}"), mode)


@pytest.fixture(scope="module", params=["target", "strict"])
def world(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> World:
    return worlds(tmp_path_factory, request.param)


@pytest.fixture(scope="module")
def seatbelt(tmp_path_factory: pytest.TempPathFactory) -> World:
    return worlds(tmp_path_factory, "seatbelt")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in [k for k in os.environ if k.startswith("GIT_")] + ["CDPATH", "CLAUDE_PROJECT_DIR", "NX_SERVICE_URL"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NX_ROUTING_LOG_PATH", str(tmp_path / "routing.jsonl"))
    monkeypatch.setenv("NX_HOOK_PYTHON", sys.executable)


def codex_answer(w: World, monkeypatch: pytest.MonkeyPatch, body: object) -> str | None:
    """What Codex reads from the hook: the verb's stdout through the adapter, which Codex's parser must accept."""
    monkeypatch.setattr(guard, "_command", w.command)
    result = guard.run(body)  # type: ignore[arg-type]
    assert not result.crashed
    answer = adapt_stdout("PreToolUse", result.stdout).stdout
    assert parser_verdict("PreToolUse", answer) is None, answer
    return answer


def denies(answer: str | None) -> bool:
    return answer is not None and json.loads(answer)["hookSpecificOutput"]["permissionDecision"] == "deny"


# -- G2: the subagent Git guard, project mode target and strict --------------------------------------------------------------------


def test_a_childs_commit_in_the_primary_is_denied_with_an_answer_codex_accepts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    answer = codex_answer(world, monkeypatch, payload(f"git -C {world.layout.primary} commit --allow-empty -m x", world.layout.nested))
    assert denies(answer)
    body = json.loads(answer)  # type: ignore[arg-type]
    assert "reason" not in body["hookSpecificOutput"], "Codex refuses the Claude envelope's legacy key and then runs the command"
    assert body["hookSpecificOutput"]["permissionDecisionReason"].strip()


def test_a_childs_push_from_the_primary_is_denied(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert denies(codex_answer(world, monkeypatch, payload("git push origin develop", world.layout.primary)))
    assert denies(codex_answer(world, monkeypatch, payload(f"git -C {world.layout.primary} push origin develop", world.layout.nested)))


@pytest.mark.parametrize("command", ["git add -A", "git reset --hard HEAD~1", "git checkout -- f.txt", "git stash"])
def test_the_other_write_verbs_in_the_primary_are_denied(world: World, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    assert denies(codex_answer(world, monkeypatch, payload(command, world.layout.primary)))


def test_a_commit_in_the_childs_own_linked_worktree_is_allowed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert codex_answer(world, monkeypatch, payload("git commit --allow-empty -m x", world.layout.nested)) is None
    assert codex_answer(world, monkeypatch, payload(f"git -C {world.layout.nested} commit --allow-empty -m x", world.layout.nested)) is None


@pytest.mark.parametrize("command", ["git status", "git diff HEAD", "git log --oneline -3", "ls -la", "python3 -c 'print(1)'"])
def test_reads_and_other_commands_are_allowed_even_in_the_primary(world: World, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    assert codex_answer(world, monkeypatch, payload(command, world.layout.primary)) is None


def test_the_parent_thread_has_no_agent_id_and_is_not_checked(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for command in ("git commit --allow-empty -m x", "git push origin develop", f"git -C {world.layout.primary} reset --hard"):
        assert codex_answer(world, monkeypatch, payload(command, world.layout.primary, child=False)) is None, command


def test_the_projects_own_setting_decides_what_applies(seatbelt: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The default, the seatbelt, denies only what cannot be undone: a child's commit and plain push pass, a force push does not."""
    commit = codex_answer(seatbelt, monkeypatch, payload("git commit --allow-empty -m x", seatbelt.layout.primary))
    push = codex_answer(seatbelt, monkeypatch, payload("git push origin develop", seatbelt.layout.primary))
    force = codex_answer(seatbelt, monkeypatch, payload("git push --force origin develop", seatbelt.layout.primary))
    assert commit is None and push is None and denies(force)


def test_a_tool_that_is_not_a_shell_call_is_not_checked(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    patch = payload("", world.layout.primary, tool="apply_patch")
    patch["tool_input"] = {"command": "*** Begin Patch\n*** Add File: a.txt\n+git commit\n*** End Patch\n"}
    assert codex_answer(world, monkeypatch, patch) is None


# -- malformed input and failures: the hook says nothing or says it did not run, and never raises ---------------------------------


@pytest.mark.parametrize("body", [None, [], "git commit", 7, {}, {"tool_name": "Bash"}, {"tool_name": "Bash", "tool_input": None},
                                  {"tool_name": "Bash", "tool_input": {"command": 5}, "agent_id": "a"},
                                  {"tool_name": "Bash", "tool_input": {"command": ["git", "commit"]}, "agent_id": "a", "cwd": 3}])
def test_malformed_input_prints_nothing(world: World, monkeypatch: pytest.MonkeyPatch, body: object) -> None:
    assert codex_answer(world, monkeypatch, body) is None


def _script(tmp_path: Path, text: str) -> list[str]:
    path = tmp_path / "rule.py"
    path.write_text(text, encoding="utf-8")
    return [sys.executable, str(path)]


@pytest.mark.parametrize(("source", "why"), [
    ("raise RuntimeError('boom')", "exit 1"),
    ("import sys; sys.exit(3)", "exit 3"),
    ("print('plain words')", "no JSON object"),
    ("print('[1, 2]')", "no JSON object"),
    ("import threading; threading.Event().wait()", "no answer within"),
])
def test_a_guard_that_fails_lets_the_command_run_and_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str, why: str) -> None:
    """Codex runs the command whenever the hook fails, so the verb fails open; the notice is the only trace (docs/mcp-hosts.md)."""
    monkeypatch.setattr(guard, "_command", lambda script: _script(tmp_path, source))
    monkeypatch.setattr(guard, "GUARD_TIMEOUT_S", 1.0)
    result = guard.run(payload("git commit -m x", tmp_path))
    assert result.stdout is not None
    answer = adapt_stdout("PreToolUse", result.stdout).stdout
    assert parser_verdict("PreToolUse", answer) is None
    body = json.loads(answer)  # type: ignore[arg-type]
    assert set(body) == {"systemMessage"} and "did not run" in body["systemMessage"] and why in body["systemMessage"]


def test_a_missing_script_lets_the_command_run_and_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(guard, "scripts_dir", lambda: tmp_path / "nowhere")
    result = guard.run(payload("git commit -m x", tmp_path))
    assert result.stdout is not None and "not in this install" in json.loads(result.stdout)["systemMessage"]


def test_the_wheel_carries_the_plugins_script_directory_and_an_editable_install_links_it() -> None:
    import tomllib  # noqa: PLC0415

    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]
    assert config["wheel"]["force-include"]["conexus/hooks/scripts"] == "nexus/_resources/hook-scripts"
    assert "conexus/hooks/scripts" in config["sdist"]["include"]
    link = ROOT / "src/nexus/_resources/hook-scripts"
    assert link.is_symlink() and link.resolve() == (ROOT / "conexus/hooks/scripts").resolve()


def test_the_script_the_verb_runs_is_the_claude_plugins_own_file() -> None:
    assert guard.scripts_dir().joinpath(*guard.RULE_SCRIPT).resolve() == (
        ROOT / "conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py").resolve()


# -- through nx-hook, as Codex runs it ----------------------------------------------------------------------------------------------


def test_through_nx_hook_the_deny_is_what_codex_accepts_and_the_exit_is_zero(tmp_path_factory: pytest.TempPathFactory, tmp_path: Path) -> None:
    layout = R.build(tmp_path_factory.mktemp("entry") / "repos", settings={"subagent_git": "target"})
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in ("CDPATH", "CLAUDE_PROJECT_DIR")}
    env.update({"NX_ROUTING_LOG_PATH": str(tmp_path / "routing.jsonl"), "NEXUS_CONFIG_DIR": str(tmp_path / "nx"),
                "NX_HOOK_PYTHON": sys.executable})

    def hook(body: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "nexus._hook_runtime.entry", "codex-git-guard", "--codex"], input=json.dumps(body),
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=tmp_path)

    denied = hook(payload("git commit --allow-empty -m x", layout.primary))
    assert denied.returncode == 0, denied.stderr
    assert denies(denied.stdout) and parser_verdict("PreToolUse", denied.stdout) is None
    assert "reason" not in json.loads(denied.stdout)["hookSpecificOutput"]
    parent = hook(payload("git commit --allow-empty -m x", layout.primary, child=False))
    assert parent.returncode == 0 and parent.stdout.strip() == ""
    assert hook({}).returncode == 0


# -- G1: the user's own push policy hook, through the same adapter ---------------------------------------------------------------------


def _g1(tmp_path: Path, command: str, cwd: Path) -> str | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"HOME": str(tmp_path / "g1home"), "USERPROFILE": str(tmp_path / "g1home"), "NX_ROUTING_LOG_PATH": str(tmp_path / "g1.jsonl")})
    (tmp_path / "g1home").mkdir(exist_ok=True)
    done = subprocess.run([sys.executable, str(G1)], input=json.dumps(payload(command, cwd)), capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=30, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_push_policy_hook_denies_a_bare_push_and_its_answer_is_adapted(tmp_path: Path) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    (layout.primary / "scripts").mkdir()
    (layout.primary / "scripts/git-push-develop.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    raw = _g1(tmp_path, "git push origin develop", layout.primary)
    assert "reason" in json.loads(raw)["hookSpecificOutput"], "the raw deny carries the key Codex refuses (268-research-20)"
    assert parser_verdict("PreToolUse", raw) is not None
    adapted = adapt_stdout("PreToolUse", raw).stdout
    assert denies(adapted) and parser_verdict("PreToolUse", adapted) is None
    assert "bare `git push`" in json.loads(adapted)["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("command", ["git status", "git push origin feature/x", "scripts/git-push-develop.sh abc develop"])
def test_the_push_policy_hook_allows_what_it_does_not_name(tmp_path: Path, command: str) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    (layout.primary / "scripts").mkdir()
    (layout.primary / "scripts/git-push-develop.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    adapted = adapt_stdout("PreToolUse", _g1(tmp_path, command, layout.primary)).stdout
    assert not denies(adapted) and parser_verdict("PreToolUse", adapted) is None


# -- the registration ----------------------------------------------------------------------------------------------------------------


def test_the_package_registers_the_guard_on_shell_calls_only_and_it_fails_open() -> None:
    from nexus._hook_runtime.entry import VERB_TABLE  # noqa: PLC0415

    (group,) = json.loads(CODEX_HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert group["matcher"] == "Bash"
    (handler,) = group["hooks"]
    assert handler["type"] == "command" and handler["command"] == "nx-hook codex-git-guard --codex"
    assert handler.get("onFailure", "continue") == "continue"
    assert VERB_TABLE["codex-git-guard"] == "nexus.hooks.codex_git_guard"
    # Codex kills the hook at its timeout and runs the command; the verb's own bound must be inside it.
    assert guard.GUARD_TIMEOUT_S < handler["timeout"]
