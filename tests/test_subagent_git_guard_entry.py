# SPDX-License-Identifier: AGPL-3.0-or-later
"""The subagent git guard's entry point, ``subagent_git_write_requires_orchestrator.py``: how it is wired and what it does
with a payload, whatever the rules decide. The rules are in ``_user_git_seatbelt`` and ``tests/test_user_git_seatbelt.py``.

These tests came from the files of the deleted ``strict`` and ``target`` modes (RDR-260, nexus-h0krx.3).
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import pytest

from tests._platform import WINDOWS_SHEBANG, install_windows_exe_fake
from tests.hooks.audience_harness import plain_home

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = PROJECT_ROOT / "conexus" / "hooks" / "scripts"
GUARD = SCRIPTS / "routing" / "subagent_git_write_requires_orchestrator.py"
HARNESS = PROJECT_ROOT / "tests" / "hooks" / "audience_harness.py"
#: The seatbelt denies this text in any cwd, so a pass means the guard did not run its rules.
DENIED = "git branch -D topic"


@pytest.fixture()
def home(tmp_path: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(plain_home(tmp_path / "acct-home"))


def _spawn(
    script: pathlib.Path, stdin: str, home: pathlib.Path, *, process_cwd: pathlib.Path | None = None, **env_extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "NX_HOOK_PYTHON": sys.executable,
        "NX_ROUTING_LOG_PATH": str(home / "routing.jsonl"),
        "NEXUS_CONFIG_DIR": str(home / "cfg"),
        "NX_DROPPED_WRITES_LOG_PATH": str(home / "dropped.jsonl"),
        **env_extra,
    }
    env.pop("NX_SERVICE_URL", None)
    if "CLAUDE_PROJECT_DIR" not in env_extra:
        env.pop("CLAUDE_PROJECT_DIR", None)
    return subprocess.run(
        [sys.executable, str(HARNESS), str(home), str(script)],
        input=stdin, capture_output=True, text=True, timeout=60, env=env, encoding="utf-8", cwd=process_cwd,
    )


def _payload(cmd: str, *, agent: bool = True, tool: str = "Bash", cwd: pathlib.Path | None = None) -> str:
    body: dict[str, object] = {"tool_name": tool, "tool_input": {"command": cmd}, "session_id": "s-entry"}
    if agent:
        body |= {"agent_id": "aworker-x-1", "agent_type": "general-purpose"}
    if cwd is not None:
        body["cwd"] = str(cwd)
    return json.dumps(body)


def _denies(done: subprocess.CompletedProcess[str]) -> bool:
    assert done.returncode == 0, done.stderr
    if not done.stdout:
        return False
    return json.loads(done.stdout)["hookSpecificOutput"].get("permissionDecision") == "deny"


def test_the_one_copy_is_wired(home: pathlib.Path) -> None:
    """Every script the plugin's Bash PreToolUse entries name gets the same denied command, and exactly the guard answers
    deny: an entry dropped or pointing at another file leaves nothing denying."""
    hooks = json.loads((PROJECT_ROOT / "conexus" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    scripts = [
        PROJECT_ROOT / "conexus" / arg.replace("${CLAUDE_PLUGIN_ROOT}/", "")
        for entry in hooks["hooks"]["PreToolUse"] if "Bash" in entry.get("matcher", "").split("|")
        for hook in entry.get("hooks", [])
        for arg in hook.get("args", []) if isinstance(arg, str) and arg.endswith(".py")
    ]
    assert scripts and all(p.is_file() for p in scripts), scripts
    denying = [p for p in scripts if _denies(_spawn(p, _payload(DENIED, cwd=home), home))]
    assert denying == [GUARD], f"hooks.json runs {[p.name for p in scripts]}; denying: {[p.name for p in denying]}"
    assert "subagent_git_write_requires_orchestrator:" in (SCRIPTS / "routing" / "registry.yaml").read_text(encoding="utf-8")
    assert importlib.util.find_spec("nexus.hooks.subagent_git_write_gate") is None, "the wheel carries a second copy"


def test_only_a_subagents_bash_call_is_gated(home: pathlib.Path) -> None:
    assert _denies(_spawn(GUARD, _payload(DENIED, cwd=home), home)), "non-vacuity: a subagent's Bash call is denied"
    assert not _denies(_spawn(GUARD, _payload(DENIED, agent=False, cwd=home), home)), "the main conversation was gated"
    assert not _denies(_spawn(GUARD, _payload(DENIED, tool="Read", cwd=home), home)), "a non-Bash tool was gated"


@pytest.mark.parametrize(
    "stdin",
    ["not json", "", "[]", json.dumps({"agent_id": "aworker-x-1", "tool_name": "Bash"})],
    ids=["junk", "empty", "non-object", "no-command"],
)
def test_malformed_input_never_wedges_bash(stdin: str, home: pathlib.Path) -> None:
    done = _spawn(GUARD, stdin, home)
    assert done.returncode == 0, done.stderr
    assert "deny" not in done.stdout


def test_a_payload_without_cwd_reads_the_checkout_claude_project_dir_names(home: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """``git checkout -- f`` is denied only where there is work to lose, so the verdict shows which checkout was read."""
    repo = tmp_path / "dirty"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    (repo / "f").write_text("one\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "f"], ["commit", "-q", "-m", "c"]):
        subprocess.run([*git, *args], check=True, capture_output=True, env=env)
    (repo / "f").write_text("two\n", encoding="utf-8")
    command = _payload("git checkout -- f")
    assert _denies(_spawn(GUARD, command, home, CLAUDE_PROJECT_DIR=str(repo)))
    assert not _denies(_spawn(GUARD, command, home, CLAUDE_PROJECT_DIR=str(tmp_path)))
    # The hook's own working directory is wherever Claude Code started it, never the agent's checkout.
    assert not _denies(_spawn(GUARD, command, home, process_cwd=repo))


def test_a_hostile_300kb_command_is_scanned_in_linear_time(home: pathlib.Path) -> None:
    """A slice per match makes a scan quadratic: 50,000 ``$VAR`` words then take minutes. The ceiling is far above a quiet run."""
    command = "git " + "$VAR " * 50_000 + "; " + DENIED
    started = time.monotonic()
    assert _denies(_spawn(GUARD, _payload(command, cwd=home), home))
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    ("source", "note"),
    [
        ("raise RuntimeError('broken at import')\n", "user-mode seatbelt could not be imported"),
        ("def decide(command, cwd):\n    raise RuntimeError('boom')\n", "user-mode seatbelt raised RuntimeError"),
    ],
    ids=["unimportable", "raising"],
)
def test_a_broken_seatbelt_passes_the_command_and_notes_a_hook_error(
    source: str, note: str, home: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    copy = tmp_path / "plugin-copy"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    (home / ".config" / "nexus" / "logs").mkdir(parents=True)
    guard = copy / "routing" / GUARD.name
    assert _denies(_spawn(guard, _payload(DENIED, cwd=home), home)), "non-vacuity: the copy denies while its seatbelt works"
    (copy / "routing" / "_user_git_seatbelt.py").write_text(source, encoding="utf-8")
    shutil.rmtree(copy / "routing" / "__pycache__", ignore_errors=True)
    assert not _denies(_spawn(guard, _payload(DENIED, cwd=home), home))
    log = (home / ".config" / "nexus" / "logs" / "hook.log").read_text(encoding="utf-8")
    assert log.count(note) == 1, log


def test_the_subagent_stop_hook_delivers_its_nudge(home: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """The real shim (``nx_hook_shim.main``) with a stub ``nx-hook`` that prints a nudge: the nudge reaches stdout within the
    timeout hooks.json gives the hook."""
    hooks = json.loads((PROJECT_ROOT / "conexus" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    timeout = min(int(h["timeout"]) for e in hooks["hooks"]["SubagentStop"] for h in e["hooks"])
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = "import sys\nsys.stdin.buffer.read()\nprint('NUDGE-DELIVERED')\n"
    if sys.platform == "win32":  # the plugin's PATH lookup refuses a .cmd or .bat hit
        install_windows_exe_fake(bindir, "nx-hook", WINDOWS_SHEBANG + "\n" + stub)
    else:
        (bindir / "nx-hook").write_text(f"#!{sys.executable}\n{stub}", encoding="utf-8")
        (bindir / "nx-hook").chmod(0o755)
    code = (
        f"import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\n"
        f"import _audience\n_audience._ACCOUNT_HOME_OVERRIDE = {str(home)!r}\n"
        "import nx_hook_shim as shim\nsys.exit(shim.main(['subagent-stop-t1-nudge']))\n"
    )
    env = {
        **os.environ,
        "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
        "NX_TOOLS_DIR": str(tmp_path / "no-tools"),  # read before PATH: never the developer's install
        "CLAUDE_PROJECT_DIR": str(tmp_path),
    }
    done = subprocess.run(
        [sys.executable, "-c", code], input=json.dumps({"cwd": str(tmp_path), "session_id": "s"}).encode(),
        capture_output=True, env=env, timeout=timeout,
    )
    assert done.returncode == 0 and b"NUDGE-DELIVERED" in done.stdout, (done.returncode, done.stdout, done.stderr)


def test_the_cd_habit_is_where_an_agent_reads_it() -> None:
    """After a ``cd``, git is chained with ``&&`` or given ``-C`` (nexus-h0krx.7): the rules file, inside the 8,000 characters
    the hook allows it, and the shared agent protocol."""
    rules = (PROJECT_ROOT / ".nexus" / "subagent-rules.md").read_text(encoding="utf-8")
    assert len(rules) <= 8000, f"the hook leaves out a rules file over 8,000 characters ({len(rules)})"
    assert "in your own commands" in rules and "chain git with `&&` or use `git -C <your worktree>`" in rules
    protocol = (PROJECT_ROOT / "conexus" / "resources" / "agent-shared" / "CONTEXT_PROTOCOL.md").read_text(encoding="utf-8")
    assert "chain the git command with `&&`" in protocol and "`git -C <worktree>`" in protocol
