# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4; src/nexus/hooks/codex_git_guard.py, scripts/codex/hooks.json, src/nexus/_hook_runtime/codex_adapter.py
"""The subagent Git guard under Codex, without a Codex binary (RDR-268 Gap 2, nexus-e7rm4).

The input is a PreToolUse payload as Codex 0.179.0-alpha.5.1 sent it for a delegated child's shell call
(tests/fixtures/codex_hooks/pre_tool_use_child_bash.captured.json: ``agent_id``, ``agent_type``, ``tool_name`` ``Bash``,
``tool_input.command``, and ``cwd`` that is the command's own working directory). The rule script is the Claude plugin's, run by
the verb unchanged against real repositories. It has one behaviour, the seatbelt: it denies the Git forms that cannot be undone and
passes a plain commit, add and push. Every answer goes through the adapter and the port of Codex's parser
(tests/_codex_hook_oracle.py), and ``tests/test_codex_git_guard_live.py`` runs the real binary against the same answers.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from nexus import bounded_subprocess
from nexus._hook_runtime.codex_adapter import adapt_stdout
from nexus.hooks import codex_git_guard as guard
from tests._codex_hook_oracle import parser_verdict
from tests._module_seam import setattr_in

ROOT = Path(__file__).resolve().parents[2]
CAPTURED = json.loads((ROOT / "tests/fixtures/codex_hooks/pre_tool_use_child_bash.captured.json").read_text(encoding="utf-8"))
CODEX_HOOKS = ROOT / "scripts/codex/hooks.json"
RULE_SCRIPT = ROOT / "conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py"
#: A text rule: denied in any directory, so a verdict on it says whether the guard treated the call as a child's.
TEXT_DENY = "git branch -D topic"


def q(path: Path) -> str:
    """A path as a command carries it: forward slashes and quoted, so a Windows backslash is not read as an escape."""
    return shlex.quote(path.as_posix())


def payload(command: str, cwd: Path, *, child: bool = True, tool: str = "Bash") -> dict[str, Any]:
    body = {**CAPTURED, "cwd": str(cwd), "tool_name": tool, "tool_input": {"command": command}}
    if not child:
        body.pop("agent_id"), body.pop("agent_type")
    return body


def _git(cwd: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env, check=True, capture_output=True)


@dataclass(frozen=True)
class Layout:
    dirty: Path  #: a checkout with an uncommitted change to ``f``: ``git checkout -- f`` there would discard it
    clean: Path  #: a checkout with nothing to lose
    nested: Path  #: a linked worktree of ``dirty``, clean


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "develop")
    (path / "f").write_text("one\n", encoding="utf-8")
    _git(path, "add", "f")
    _git(path, "commit", "-q", "-m", "seed")
    return path


@pytest.fixture(scope="module")
def layout(tmp_path_factory: pytest.TempPathFactory) -> Layout:
    root = tmp_path_factory.mktemp("guard-repos")
    dirty, clean = _repo(root / "dirty"), _repo(root / "clean")
    nested = root / "nested"
    _git(dirty, "worktree", "add", "-q", "-b", "feature/x", str(nested))
    (dirty / "f").write_text("two\n", encoding="utf-8")
    return Layout(dirty, clean, nested)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in [k for k in os.environ if k.startswith("GIT_")] + ["CDPATH", "CLAUDE_PROJECT_DIR", "NX_SERVICE_URL"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NX_ROUTING_LOG_PATH", str(tmp_path / "routing.jsonl"))
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.setenv("NX_HOOK_PYTHON", sys.executable)


def codex_answer(body: object) -> str | None:
    """What Codex reads from the hook: the verb's stdout through the adapter, which Codex's parser must accept."""
    result = guard.run(body)  # type: ignore[arg-type]
    assert not result.crashed
    answer = adapt_stdout("PreToolUse", result.stdout).stdout
    assert parser_verdict("PreToolUse", answer) is None, answer
    return answer


def denies(answer: str | None) -> bool:
    return answer is not None and json.loads(answer)["hookSpecificOutput"]["permissionDecision"] == "deny"


# -- what the seatbelt denies and passes, for a child ----------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["git push --force origin develop", "git push -f origin develop", TEXT_DENY, "git reflog expire --all",
                                     "git config core.hooksPath /tmp/x"])
def test_a_childs_text_rule_command_is_denied_in_any_directory_with_an_answer_codex_accepts(layout: Layout, command: str) -> None:
    for cwd in (layout.dirty, layout.clean, layout.nested):
        answer = codex_answer(payload(command, cwd))
        assert denies(answer), (command, cwd)
    body = json.loads(answer)  # type: ignore[arg-type]
    assert "reason" not in body["hookSpecificOutput"], "Codex refuses the Claude envelope's legacy key and then runs the command"
    assert body["hookSpecificOutput"]["permissionDecisionReason"].strip()


def test_a_state_rule_command_is_denied_where_the_payload_cwd_has_work_to_lose(layout: Layout) -> None:
    assert denies(codex_answer(payload("git checkout -- f", layout.dirty)))
    assert codex_answer(payload("git checkout -- f", layout.clean)) is None, "nothing to lose there"
    assert codex_answer(payload("git checkout -- f", layout.nested)) is None, "the linked worktree is clean"


def test_a_dash_c_path_names_the_checkout_whatever_the_payload_cwd(layout: Layout) -> None:
    assert denies(codex_answer(payload(f"git -C {q(layout.dirty)} checkout -- f", layout.clean)))
    assert codex_answer(payload(f"git -C {q(layout.clean)} checkout -- f", layout.dirty)) is None


def test_the_payload_cwd_decides_not_the_working_directory_of_the_hook_process(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex starts the hook where it started; ``cwd`` in the payload is the command's directory (observed live)."""
    monkeypatch.chdir(layout.dirty)
    assert codex_answer(payload("git checkout -- f", layout.clean)) is None
    monkeypatch.chdir(layout.clean)
    assert denies(codex_answer(payload("git checkout -- f", layout.dirty)))


@pytest.mark.parametrize("command", ["git commit --allow-empty -m x", "git add -A", "git push origin develop", "git commit -am x && git push",
                                     "git rebase develop", "git merge feature/x", "git stash list"])
def test_a_childs_plain_commit_add_and_push_pass_as_a_claude_subagents_do(layout: Layout, command: str) -> None:
    """Today's behaviour, pinned so a change to it is a decision: the seatbelt does not stop ordinary commits and pushes."""
    for cwd in (layout.dirty, layout.nested):
        assert codex_answer(payload(command, cwd)) is None, (command, cwd)


@pytest.mark.parametrize("command", ["git status", "git diff HEAD", "git log --oneline -3", "ls -la", "python3 -c 'print(1)'"])
def test_reads_and_other_commands_pass(layout: Layout, command: str) -> None:
    assert codex_answer(payload(command, layout.dirty)) is None


# -- the parent thread and the calls that are not shell commands -----------------------------------------------------------------


def test_the_parent_thread_has_no_agent_id_and_is_not_checked(layout: Layout) -> None:
    for command in (TEXT_DENY, "git push --force origin develop", "git checkout -- f"):
        assert codex_answer(payload(command, layout.dirty, child=False)) is None, command


def test_a_parent_call_starts_no_process_and_prints_no_notice_even_with_no_script(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer is given before anything is spawned or looked for: a parent call pays nothing and never sees the notice."""

    def spawned(*a: object, **k: object) -> None:
        raise AssertionError("a process was started for a parent's call")

    setattr_in(monkeypatch, bounded_subprocess, "subprocess.Popen", spawned)
    monkeypatch.setattr(bounded_subprocess, "run_bounded", spawned)
    monkeypatch.setattr(guard, "scripts_dir", lambda: layout.clean / "nowhere")
    result = guard.run(payload(TEXT_DENY, layout.dirty, child=False))
    assert not result.crashed and result.stdout is None


#: Every shape ``agent_id`` can take on the wire. The rule script's own test is ``str(payload.get("agent_id") or "")``: a value
#: whose text is not empty makes the call a child's.
AGENT_ID_SHAPES: dict[str, dict[str, Any]] = {
    "missing": {}, "empty": {"agent_id": ""}, "null": {"agent_id": None}, "zero": {"agent_id": 0}, "false": {"agent_id": False},
    "empty-list": {"agent_id": []}, "empty-object": {"agent_id": {}}, "text": {"agent_id": "a-1"}, "blank": {"agent_id": " "},
    "number": {"agent_id": 5}, "true": {"agent_id": True}, "list": {"agent_id": ["a"]},
}


def _script_denies(body: dict[str, Any], tmp_path: Path) -> bool:
    env = {**os.environ, "NX_HOOK_PYTHON": sys.executable}
    done = subprocess.run([sys.executable, str(RULE_SCRIPT)], input=json.dumps(body), capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=60, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    return bool(done.stdout.strip()) and json.loads(done.stdout)["hookSpecificOutput"].get("permissionDecision") == "deny"


@pytest.mark.parametrize("shape", sorted(AGENT_ID_SHAPES))
def test_the_verbs_child_test_agrees_with_the_rule_scripts_for_every_agent_id_shape(shape: str, layout: Layout, tmp_path: Path) -> None:
    body = {**payload(TEXT_DENY, layout.clean, child=False), **AGENT_ID_SHAPES[shape]}
    by_script = _script_denies(body, tmp_path)
    assert guard.is_child(body) is by_script, f"the verb and the script disagree on agent_id {AGENT_ID_SHAPES[shape]!r}"
    assert denies(codex_answer(body)) is by_script
    if not by_script:
        assert guard.run(body).stdout is None


def test_the_agent_id_shapes_cover_both_verdicts(layout: Layout) -> None:
    """Non-vacuity for the table above: some shapes are a child's and some are not."""
    verdicts = {name: guard.is_child({**payload(TEXT_DENY, layout.clean, child=False), **extra}) for name, extra in AGENT_ID_SHAPES.items()}
    assert any(verdicts.values()) and not all(verdicts.values()), verdicts


@pytest.mark.parametrize("tool", ["apply_patch", "write_stdin", "Read"])
def test_a_tool_that_is_not_a_shell_call_is_not_checked(layout: Layout, tool: str) -> None:
    """``write_stdin`` into a shell that is already open carries text, not a command line, and Codex does not send it to a Bash matcher."""
    body = payload("", layout.dirty, tool=tool)
    body["tool_input"] = {"command": f"*** Begin Patch\n*** Add File: a.txt\n+{TEXT_DENY}\n*** End Patch\n", "chars": f"{TEXT_DENY}\n"}
    assert codex_answer(body) is None


# -- malformed input and failures: the hook says nothing or says it did not run, and never raises ---------------------------------


@pytest.mark.parametrize("body", [None, [], "git commit", 7, {}, {"tool_name": "Bash"}, {"tool_name": "Bash", "tool_input": None},
                                  {"tool_name": "Bash", "tool_input": {"command": 5}, "agent_id": "a"},
                                  {"tool_name": "Bash", "tool_input": {"command": ["git", "commit"]}, "agent_id": "a", "cwd": 3}])
def test_malformed_input_prints_nothing(body: object) -> None:
    assert codex_answer(body) is None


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


# -- the time a child's call can take: inside the hook's own timeout, reaping a hung script included --------------------------------


def _handler() -> dict[str, Any]:
    (group,) = json.loads(CODEX_HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    (handler,) = group["hooks"]
    return handler


def test_the_worst_case_of_a_call_is_inside_the_hook_timeout() -> None:
    """Codex kills the hook at its timeout and runs the command, so a hung script must be answered, killed and reaped before that.
    ``run_bounded`` reaps for up to ``REAP_TIMEOUT_S`` after its own timeout; the sum is what has to fit, with a second for the
    ``nx-hook`` process to start."""
    worst = guard.GUARD_TIMEOUT_S + bounded_subprocess.REAP_TIMEOUT_S + 1.0
    assert worst < _handler()["timeout"], (guard.GUARD_TIMEOUT_S, bounded_subprocess.REAP_TIMEOUT_S, _handler()["timeout"])


def test_a_script_that_leaves_a_grandchild_holding_the_pipe_is_answered_at_the_bound(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = ("import subprocess, sys, threading\n"
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              "threading.Event().wait()\n")
    monkeypatch.setattr(guard, "_command", lambda script: _script(tmp_path, source))
    monkeypatch.setattr(guard, "GUARD_TIMEOUT_S", 1.0)
    began = time.monotonic()
    result = guard.run(payload("git commit -m x", tmp_path))
    elapsed = time.monotonic() - began
    assert result.stdout is not None and "no answer within" in json.loads(result.stdout)["systemMessage"]
    assert elapsed < 1.0 + bounded_subprocess.REAP_TIMEOUT_S, elapsed


def _hanging_git(tmp_path: Path) -> tuple[Path, Path]:
    """A ``git`` that records its pid and then outlives any limit this file sets (a shell stub: the process waits, not Python)."""
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    pidfile = tmp_path / "stub-git.pid"
    git = bin_dir / "git"
    git.write_text(f'#!/bin/sh\necho $$ > "{pidfile}"\nexec sleep 60\n', encoding="utf-8")
    git.chmod(0o755)
    return bin_dir, pidfile


def _running(pid: int) -> bool:
    """Whether *pid* is a live process: a zombie waiting to be reaped does not count."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, encoding="utf-8", check=False).stdout.strip()
    return bool(state) and not state.startswith("Z")


@pytest.mark.skipif(sys.platform == "win32", reason="the stub is a shell script and the group kill is POSIX")
def test_hitting_the_limit_kills_the_git_process_the_script_started(layout: Layout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The state rules ask git about the checkout. A git that outlives the limit is killed with the script, not left running."""
    bin_dir, pidfile = _hanging_git(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(guard, "GUARD_TIMEOUT_S", 1.0)
    result = guard.run(payload("git checkout -- f", layout.dirty))
    assert result.stdout is not None and "no answer within" in json.loads(result.stdout)["systemMessage"]
    assert pidfile.exists(), "non-vacuity: the script did start the stub git"
    pid = int(pidfile.read_text(encoding="utf-8").strip())
    for _ in range(80):  # the kill is sent before run() returns; this waits only for the orphan to be reaped
        if not _running(pid):
            break
        threading.Event().wait(0.05)
    assert not _running(pid), f"the stub git ({pid}) is still running after the limit"


@pytest.mark.skipif(sys.platform == "win32", reason="the stub is a shell script and the group kill is POSIX")
def test_hitting_the_limit_leaves_the_later_commands_on_the_line_unchecked(layout: Layout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The cost of the limit, stated in the verb's docstring: a force push that follows a slow probe on one line is not read."""
    line = "git checkout -- f && git push --force origin develop"
    assert denies(codex_answer(payload(line, layout.clean))), "non-vacuity: with git answering, the line is denied"
    bin_dir, _ = _hanging_git(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(guard, "GUARD_TIMEOUT_S", 1.0)
    result = guard.run(payload(line, layout.clean))
    assert result.stdout is not None and set(json.loads(result.stdout)) == {"systemMessage"}


# -- the script the verb runs ---------------------------------------------------------------------------------------------------------


def _files(tree: Path) -> dict[str, bytes]:
    return {p.relative_to(tree).as_posix(): p.read_bytes() for p in sorted(tree.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def test_the_script_directory_in_the_package_is_the_claude_plugins_own_files() -> None:
    """A Windows checkout holds a copy of the directory where a POSIX one holds a symlink to it; either way the contents are the
    plugin's, byte for byte, and a difference fails here."""
    mapped = ROOT / "src/nexus/_resources/hook-scripts"
    plugin = ROOT / "conexus/hooks/scripts"
    assert mapped.exists(), "the package has no hook-scripts directory"
    if mapped.is_symlink():
        assert mapped.resolve() == plugin.resolve()
    assert _files(mapped) == _files(plugin)
    assert _files(plugin), "non-vacuity: the plugin directory holds files"


def test_the_pyproject_maps_the_plugins_script_directory_into_the_wheel_and_the_sdist() -> None:
    import tomllib  # noqa: PLC0415

    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]
    assert config["wheel"]["force-include"]["conexus/hooks/scripts"] == "nexus/_resources/hook-scripts"
    assert "conexus/hooks/scripts" in config["sdist"]["include"]


def test_the_script_the_verb_runs_is_the_claude_plugins_own_file() -> None:
    assert _files(guard.scripts_dir().joinpath(*guard.RULE_SCRIPT).parent)[RULE_SCRIPT.name] == RULE_SCRIPT.read_bytes()


def test_the_verb_starts_the_script_with_a_console_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Windows ``pythonw`` child has no stdout to write the answer to."""
    from nexus.util import nx_argv  # noqa: PLC0415

    setattr_in(monkeypatch, guard, "sys.executable", r"C:\Python\pythonw.exe")
    monkeypatch.setattr(nx_argv, "_platform", lambda: "win32")
    assert guard._command(Path("rule.py"))[0] == r"C:\Python\python.exe"
    monkeypatch.setattr(nx_argv, "_platform", lambda: "linux")
    assert guard._command(Path("rule.py"))[0] == r"C:\Python\pythonw.exe", "off Windows the interpreter is passed through unchanged"


# -- through nx-hook, as Codex runs it ----------------------------------------------------------------------------------------------


def test_through_nx_hook_the_deny_is_what_codex_accepts_and_the_exit_is_zero(layout: Layout, tmp_path: Path) -> None:
    """The one subprocess test of the whole chain. The environment is built from nothing but what the chain needs, so a developer's
    own variables and settings cannot move the verdict."""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
    home = tmp_path / "home"
    home.mkdir()
    env.update({"HOME": str(home), "NX_ROUTING_LOG_PATH": str(tmp_path / "routing.jsonl"), "NEXUS_CONFIG_DIR": str(tmp_path / "nx"),
                "NX_HOOK_PYTHON": sys.executable})

    def hook(body: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "nexus._hook_runtime.entry", "codex-git-guard", "--codex"], input=json.dumps(body),
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=tmp_path)

    denied = hook(payload("git push --force origin develop", layout.dirty))
    assert denied.returncode == 0, denied.stderr
    assert denies(denied.stdout) and parser_verdict("PreToolUse", denied.stdout) is None
    assert "reason" not in json.loads(denied.stdout)["hookSpecificOutput"]
    parent = hook(payload("git push --force origin develop", layout.dirty, child=False))
    assert parent.returncode == 0 and parent.stdout.strip() == ""
    assert hook({}).returncode == 0


# -- the registration ----------------------------------------------------------------------------------------------------------------


def test_the_package_registers_the_guard_on_shell_calls_only_and_it_fails_open() -> None:
    from nexus._hook_runtime.entry import VERB_TABLE  # noqa: PLC0415

    (group,) = json.loads(CODEX_HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert group["matcher"] == "Bash"
    handler = _handler()
    assert handler["type"] == "command" and handler["command"] == "nx-hook codex-git-guard --codex"
    assert handler.get("onFailure", "continue") == "continue"
    assert VERB_TABLE["codex-git-guard"] == "nexus.hooks.codex_git_guard"
    assert guard.GUARD_TIMEOUT_S < handler["timeout"]


def test_the_status_text_claims_only_what_the_guard_checks() -> None:
    """Codex shows it for the hook's runs; the guard stops destructive Git commands of a dispatched agent, not every Git write."""
    text = _handler()["statusMessage"].lower()
    assert "destructive" in text and "dispatched" in text, text
    assert "project rules" not in text
