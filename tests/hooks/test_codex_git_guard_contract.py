# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4; src/nexus/hooks/codex_git_guard.py, conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py
"""The contract between the Codex guard command in a client and the plugin scripts it runs (nexus-e7rm4).

The scripts ship in the Codex package and the command ships in the client, so every plugin-only release puts new scripts in front of
every client that has the command, however old. No release carries the command yet, so the oldest client that has it is this tree,
and ``tests/fixtures/codex_hooks/git_guard_contract.json`` is what this tree's code sends and accepts, captured from it. Three
tests hold that line:

* what the command sends the rule script (stdin text, argv shape, environment, working directory) is the fixture's;
* the current plugin scripts, started exactly as the fixture says, exit 0 and answer in the shape the fixture says the command accepts
  (and a deny the real Codex parser takes);
* the command passes through every answer shape the fixture lists and answers a notice to anything else.

A failure means a side changed. A change to what the command sends or accepts needs a client release and breaks every older client
that is still installed, so change the plugin side to fit the fixture, or ship the client change first and refresh the fixture on
purpose: ``uv run python -m tests.hooks.test_codex_git_guard_contract`` rewrites it from this tree. Once a client release carries the
command, refresh the fixture from that tag's code (run the capture there) and keep it as the oldest sender; this tree is only
standing in until then.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from nexus import bounded_subprocess
from nexus._hook_runtime.codex_adapter import adapt_stdout
from nexus.hooks import codex_git_guard as guard
from nexus.util.nx_argv import console_python
from tests._codex_hook_oracle import parser_verdict

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/codex_hooks/git_guard_contract.json"
PACKAGE = ROOT / "codex/conexus"
CAPTURED = json.loads((ROOT / "tests/fixtures/codex_hooks/pre_tool_use_child_bash.captured.json").read_text(encoding="utf-8"))
INTERPRETER = "<the interpreter running the hook>"
SCRIPT = "<PLUGIN_ROOT>/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py"
BREAKS_OLDER_CLIENTS = ("A change here needs a client release and breaks every older client that has the command: those clients keep "
                        "sending and accepting what the fixture says while the plugin scripts move on. Fit the plugin to the fixture, "
                        "or ship the client first and refresh the fixture on purpose (see this module's docstring).")


def request(command: str) -> dict[str, Any]:
    """The payload Codex sends for a child's shell call (the captured one, with this command and a path that need not exist)."""
    return {**CAPTURED, "cwd": "/work/primary", "tool_input": {"command": command}}


def skeleton(value: Any) -> Any:
    """Keys and types, with the string values that are part of the protocol kept and every other string reduced to ``<str>``."""
    if isinstance(value, dict):
        return {k: skeleton(v) if k not in ("hookEventName", "permissionDecision") else v for k, v in value.items()}
    return "<str>" if isinstance(value, str) else value


#: What the rule script may re-exec under or read, so a developer's own shell cannot change what the contract test measures
#: (``_interpreter.reexec_if_needed`` reads the first three).
AMBIENT = ("NX_HOOK_PYTHON", "NX_TOOLS_DIR", "VIRTUAL_ENV", "CLAUDE_PROJECT_DIR")


def _env(tmp_path: Path) -> dict[str, str]:
    """The test process's environment less what steers the script's interpreter, with the plugin's own log and config paths moved aside;
    the command adds nothing else."""
    kept = {k: v for k, v in os.environ.items() if k not in AMBIENT}
    return {**kept, "NX_ROUTING_LOG_PATH": str(tmp_path / "routing.jsonl"), "NEXUS_CONFIG_DIR": str(tmp_path / "nx"),
            "PLUGIN_ROOT": str(PACKAGE), "CLAUDE_PLUGIN_ROOT": str(PACKAGE)}


def sent_by_the_command(command: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """What ``guard.run`` hands the process it starts, read at the one place it starts it."""
    seen: dict[str, Any] = {}

    def spy(argv: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.update(argv=list(argv), kwargs=kwargs)
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    for name in ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"):
        monkeypatch.setenv(name, str(PACKAGE))
    monkeypatch.setattr(bounded_subprocess, "run_bounded", spy)
    assert guard.run(request(command)).stdout is None
    argv, kwargs = seen["argv"], seen["kwargs"]
    interpreter = console_python(sys.executable) if sys.platform == "win32" else sys.executable
    assert len(argv) == 2 and Path(argv[0]) == Path(interpreter), argv
    script = Path(argv[1]).relative_to(PACKAGE).as_posix()
    return {"stdin": kwargs.get("input"), "argv": [INTERPRETER, f"<PLUGIN_ROOT>/{script}"],
            "env": None if kwargs.get("env") is None else "set", "cwd": None if kwargs.get("cwd") is None else "set",
            "stdin_is_text": isinstance(kwargs.get("input"), str)}


def answered_by_the_scripts(command: str, tmp_path: Path, sent: dict[str, Any] | None = None) -> dict[str, Any]:
    """Start the package's rule script the way *sent* (default: the fixture) says the command does, and record how it ended."""
    sent = sent or fixture()["the_command_sends"]
    argv = [sys.executable, str(PACKAGE / sent["argv"][1].removeprefix("<PLUGIN_ROOT>/"))]
    done = subprocess.run(argv, input=json.dumps(request(command)), capture_output=True, text=True, encoding="utf-8",
                          env=_env(tmp_path), cwd=tmp_path, timeout=60, check=False)
    out = done.stdout.strip()
    return {"exit": done.returncode, "stdout": None if not out else skeleton(json.loads(out)), "raw": out}


def capture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Today's contract, from this tree's code. The fixture is this, written down."""
    sends = sent_by_the_command("git branch -D topic", monkeypatch, tmp_path)
    sends["stdin"] = json.loads(sends["stdin"])
    deny, passed = (answered_by_the_scripts(c, tmp_path, sends) for c in ("git branch -D topic", "git commit -m x"))
    return {
        "about": "What nx-hook codex-git-guard in the oldest client that has it sends the plugin's rule script, and what it accepts back. "
                 "Captured from this tree (no release carries the command yet); nexus-e7rm4.",
        "the_command_sends": sends,
        "the_command_accepts": {
            "exit": 0,
            "stdout": "empty, or one JSON object; anything else is answered with a notice that the guard did not run",
            "answers": {
                "deny": {"exit": deny["exit"], "stdout": deny["stdout"]},
                "pass": {"exit": passed["exit"], "stdout": passed["stdout"]},
            },
        },
    }


def fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_fixture_describes_a_childs_call_that_inherits_the_hooks_environment_and_directory() -> None:
    """Non-vacuity for the equality in the capture test below: what the fixture says is sent is a child's call, run with no env or cwd."""
    sends = fixture()["the_command_sends"]
    assert sends["stdin"]["agent_id"] and sends["stdin"]["tool_input"]["command"] == "git branch -D topic"
    assert sends["env"] is None and sends["cwd"] is None, "the script inherits the hook's own environment and working directory"
    assert sends["stdin_is_text"] is True and len(sends["argv"]) == 2


def test_the_deny_the_scripts_give_is_one_codexs_parser_accepts_once_adapted(tmp_path: Path) -> None:
    """The scripts' answers match the fixture in the capture test; what that cannot say is that the answer is a deny Codex takes."""
    deny = answered_by_the_scripts("git branch -D topic", tmp_path)["raw"]
    assert parser_verdict("PreToolUse", adapt_stdout("PreToolUse", deny).stdout) is None, "Codex's parser refuses the adapted deny"
    assert json.loads(deny)["hookSpecificOutput"]["permissionDecision"] == "deny", "non-vacuity: the deny is a deny"
    assert answered_by_the_scripts("git commit -m x", tmp_path)["stdout"] is None, "non-vacuity: a plain commit passes"


def _fill(shape: Any) -> Any:
    """A skeleton from the fixture made concrete: each ``<str>`` becomes a word, and the protocol strings stay."""
    if isinstance(shape, dict):
        return {k: _fill(v) for k, v in shape.items()}
    return "word" if shape == "<str>" else shape


def _accepted_shapes() -> list[str]:
    """Every answer the fixture lists as accepted, as the text a script would print: its deny and its pass, and the deny's notice alone."""
    answers = fixture()["the_command_accepts"]["answers"]
    deny = _fill(answers["deny"]["stdout"])
    assert answers["pass"]["stdout"] is None and "hookSpecificOutput" in deny and "systemMessage" in deny, "non-vacuity"
    return [json.dumps(deny), json.dumps({"systemMessage": deny["systemMessage"]}), ""]


def _run_with_stdout(stdout: str, monkeypatch: pytest.MonkeyPatch) -> str | None:
    for name in ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"):
        monkeypatch.setenv(name, str(PACKAGE))
    monkeypatch.setattr(bounded_subprocess, "run_bounded", lambda argv, **kw: subprocess.CompletedProcess(list(argv), 0, stdout, ""))
    return guard.run(request("git branch -D topic")).stdout


def test_the_command_passes_through_every_answer_shape_the_fixture_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    for stdout in _accepted_shapes():
        got = _run_with_stdout(stdout, monkeypatch)
        assert (got or "") == stdout.strip(), f"the command no longer passes through a shape it accepted. {BREAKS_OLDER_CLIENTS}"


@pytest.mark.parametrize("stdout", ["plain words", "[1, 2]"])
def test_the_command_answers_a_notice_for_what_is_not_one_json_object(stdout: str, monkeypatch: pytest.MonkeyPatch) -> None:
    got = _run_with_stdout(stdout, monkeypatch)
    assert got is not None and "did not run" in json.loads(got)["systemMessage"]


def test_the_fixture_is_the_trees_own_capture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Nothing in the fixture is hand-written: capture() rebuilds all of it, and a difference names the section. The fixture is this
    tree's capture until a client release carries the verb; only then does this equality hold a client to what older clients send
    and accept (nexus-kam03 ties it to that release's tag)."""
    now, then = capture(monkeypatch, tmp_path), fixture()
    for section in ("the_command_sends", "the_command_accepts"):
        assert now[section] == then[section], f"{section} differs from the fixture. {BREAKS_OLDER_CLIENTS}"


if __name__ == "__main__":  # refresh the fixture on purpose: uv run python -m tests.hooks.test_codex_git_guard_contract
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        patch = pytest.MonkeyPatch()
        try:
            FIXTURE.write_text(json.dumps(capture(patch, Path(scratch)), indent=1) + "\n", encoding="utf-8")
        finally:
            patch.undo()
    sys.stdout.write(f"wrote {FIXTURE}\n")
