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


def _env(tmp_path: Path) -> dict[str, str]:
    """The test process's environment with the plugin's own log and config paths moved aside; the command adds nothing else."""
    return {**os.environ, "NX_ROUTING_LOG_PATH": str(tmp_path / "routing.jsonl"), "NEXUS_CONFIG_DIR": str(tmp_path / "nx"),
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


def test_what_the_command_sends_the_rule_script_is_what_the_fixture_says(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sends = fixture()["the_command_sends"]
    seen = sent_by_the_command("git branch -D topic", monkeypatch, tmp_path)
    seen["stdin"] = json.loads(seen["stdin"])
    assert seen == sends, f"{BREAKS_OLDER_CLIENTS}\n  now sent: {seen}\n  fixture:  {sends}"
    assert sends["stdin"]["agent_id"] and sends["stdin"]["tool_input"]["command"] == "git branch -D topic", "non-vacuity: a child's call"
    assert sends["env"] is None and sends["cwd"] is None, "the script inherits the hook's own environment and working directory"


def test_the_current_scripts_answer_what_the_fixture_sends_in_the_shape_the_fixture_accepts(tmp_path: Path) -> None:
    answers = fixture()["the_command_accepts"]["answers"]
    for name, command in (("deny", "git branch -D topic"), ("pass", "git commit -m x")):
        got = answered_by_the_scripts(command, tmp_path)
        assert got["exit"] == answers[name]["exit"] == 0, f"{name}: exit {got['exit']}. {BREAKS_OLDER_CLIENTS}"
        assert got["stdout"] == answers[name]["stdout"], f"{name}: the answer's shape changed. {BREAKS_OLDER_CLIENTS}\n  now: {got['stdout']}"
    deny = answered_by_the_scripts("git branch -D topic", tmp_path)["raw"]
    assert parser_verdict("PreToolUse", adapt_stdout("PreToolUse", deny).stdout) is None, "Codex's parser refuses the adapted deny"
    assert json.loads(deny)["hookSpecificOutput"]["permissionDecision"] == "deny", "non-vacuity: the deny is a deny"


@pytest.mark.parametrize(("stdout", "passes"), [
    ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "r"}}', True),
    ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "r"}, '
     '"systemMessage": "m"}', True),
    ('{"systemMessage": "m"}', True),
    ("", True),
    ("plain words", False),
    ("[1, 2]", False),
])
def test_the_command_passes_through_the_answer_shapes_the_fixture_lists_and_notices_the_rest(
        stdout: str, passes: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"):
        monkeypatch.setenv(name, str(PACKAGE))
    monkeypatch.setattr(bounded_subprocess, "run_bounded", lambda argv, **kw: subprocess.CompletedProcess(list(argv), 0, stdout, ""))
    got = guard.run(request("git branch -D topic")).stdout
    if passes:
        assert (got or "") == stdout.strip(), f"the command no longer passes through a shape it accepted. {BREAKS_OLDER_CLIENTS}"
    else:
        assert got is not None and "did not run" in json.loads(got)["systemMessage"]


def test_the_fixture_is_the_trees_own_capture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Nothing in the fixture is hand-written: capture() rebuilds all of it, and a difference names the section."""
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
