# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-2jomg.7; conexus/hooks/scripts/_audience.py,src/nexus/hooks/_audience.py
# class: U
"""RDR-258 Phase 6 rewrites for the audience helper: what the two copies and the hooks that import them do.

They replace pins that compared the source text of the helper (an AST scan of imports and the try around them) with
runs: each copy runs alone on a bare Python, a retired identity flag changes no answer, and every registered hook that
imports the helper still exits 0 on a box where the helper is missing, the git guard answering with its full deny. The
two copies' byte identity and equal answers over the corpus are tests/hooks/test_audience_parity.py's.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
from types import ModuleType

import pytest

from tests.hooks.audience_harness import plain_repo, strict_repo, write_project_settings, write_user_settings

ROOT = pathlib.Path(__file__).resolve().parents[1]
PLUGIN_COPY = ROOT / "conexus" / "hooks" / "scripts" / "_audience.py"
SRC_COPY = ROOT / "src" / "nexus" / "hooks" / "_audience.py"
SCRIPTS = ROOT / "conexus" / "hooks" / "scripts"
HOOKS_JSON = ROOT / "conexus" / "hooks" / "hooks.json"
GIT_GUARD = "routing/subagent_git_write_requires_orchestrator.py"


def _load(path: pathlib.Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


# ---------------------------------------------------------------------------
# The settings table both copies are read through (tests/hooks/test_audience_parity.py holds the byte identity and
# the corpus comparison of the two copies)
# ---------------------------------------------------------------------------

#: name -> (project file body or None, user file body or None). The bodies are written as the user's tools write them.
SETTINGS_TABLE: dict[str, tuple[object, object]] = {
    "nothing": (None, None),
    "project strict": ({"subagent_git": "strict"}, None),
    "project text and questions": (
        {"subagent_git": "seatbelt", "ci_wait": "ci-wait <sha>", "brief_questions": ["One?", "Two?"],
         "advice_block": ["pattern_kill"]}, None),
    "user strict and telemetry": (None, {"subagent_git": "strict", "telemetry": True, "t1_nudge": False}),
    "both advice lists": ({"advice_block": ["pattern_kill"]}, {"advice_block": ["whole_disk_scan"]}),
    "project tries to loosen": ({"subagent_git": "seatbelt", "telemetry": True, "t1_nudge": False}, {"advice_block": ["pattern_kill"]}),
    "project file broken": ("{not json", None),
    "user file broken": (None, "[1]"),
    "unknown keys": ({"subagent_git": "seatbelt", "nonsense": 1}, {"nonsense": 2}),
}


def _answers(
    mod: ModuleType, tmp: pathlib.Path, project: object, user: object, *, fresh: bool = True,
) -> dict[str, object]:
    home = tmp / "acct"
    repo = pathlib.Path(plain_repo(tmp / "repo"))
    home.mkdir(exist_ok=not fresh)
    mod._ACCOUNT_HOME_OVERRIDE = str(home)
    if isinstance(project, dict):
        write_project_settings(repo, **project)
    elif isinstance(project, str):
        (repo / ".nexus").mkdir(exist_ok=True)
        (repo / ".nexus" / "project.json").write_text(project, encoding="utf-8")
    if isinstance(user, dict):
        write_user_settings(home, **user)
    elif isinstance(user, str):
        path = home / ".config" / "nexus" / "conexus.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(user, encoding="utf-8")
    payload = {"cwd": str(repo)}
    return {
        "project": mod.project_settings(payload),
        "user": mod.user_settings(),
        "telemetry": mod.telemetry_enabled(),
        "t1_nudge": mod.t1_nudge_enabled(),
        "advice_blocked": sorted(mod.advice_blocked(payload)),
        "ci_wait": mod.project_text(payload, "ci_wait"),
        "brief_questions": mod.project_brief_questions(payload),
        "problems": sorted((p.file, p.key) for p in mod.read_settings(payload).problems),
    }


@pytest.mark.parametrize("copy", [PLUGIN_COPY, SRC_COPY], ids=["plugin", "wheel"])
def test_who_the_user_is_changes_no_answer(copy: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """Nothing in the helper asks who the user is (Sam, 2026-11-25): the retired maintainer flag file in the account
    home and the retired markers in the repository change no reader's answer, whatever the settings say."""
    mod = _load(copy, "p6_audience_identity")
    for name, (project, user) in SETTINGS_TABLE.items():
        slug = name.replace(" ", "_")
        plain = _answers(mod, tmp_path / "plain" / slug, project, user)
        marked_root = tmp_path / "marked" / slug
        answers = _answers_with_marks(mod, marked_root, project, user)
        assert answers == plain, name


def _answers_with_marks(mod: ModuleType, tmp: pathlib.Path, project: object, user: object) -> dict[str, object]:
    # the marks go in before the readers run; _answers then adds the settings files beside them
    (tmp / "acct" / ".config" / "nexus").mkdir(parents=True)
    (tmp / "acct" / ".config" / "nexus" / "maintainer-profile").write_text("1", encoding="utf-8")
    repo = tmp / "repo"
    plain_repo(repo)
    (repo / ".nexus").mkdir(exist_ok=True)
    (repo / ".nexus" / "dev-process.json").write_text("{}", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "agent-worktree-preflight.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    return _answers(mod, tmp, project, user, fresh=False)


# ---------------------------------------------------------------------------
# Each copy runs on a bare Python
# ---------------------------------------------------------------------------

CHILD = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import _audience as a
a._ACCOUNT_HOME_OVERRIDE = sys.argv[2]
payload = {"cwd": sys.argv[3]}
out = {
    "advice": sorted(a.advice_blocked(payload)),
    "telemetry": a.telemetry_enabled(),
    "text": a.project_text(payload, "ci_wait"),
    "foreign": sorted(m for m in sys.modules if m.split(".")[0] not in sys.stdlib_module_names
                      and not m.startswith("_") and m != "__main__"),
}
print(json.dumps(out))
"""


@pytest.mark.parametrize("copy", [PLUGIN_COPY, SRC_COPY], ids=["plugin", "wheel"])
def test_a_copy_of_the_helper_runs_alone_on_isolated_python_and_ignores_every_home_variable(
    copy: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    """The helper is stdlib-only and reads one environment variable. Run alone under ``python -I -S`` (no site-packages,
    so no nexus), with HOME, XDG_CONFIG_HOME, NEXUS_CONFIG_DIR and USERPROFILE all pointing at a directory that holds a
    settings file turning telemetry on, it answers from the account home it was given and imports nothing outside the
    standard library."""
    lone = tmp_path / "lone"
    lone.mkdir()
    shutil.copy(copy, lone / "_audience.py")
    home = tmp_path / "acct"
    home.mkdir()
    repo = strict_repo(tmp_path / "repo", ci_wait="ci-wait <sha>", advice_block=["pattern_kill"])
    evil = tmp_path / "evil"
    write_user_settings(evil, telemetry=True)
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "CLAUDE_PROJECT_DIR"}}
    env.update(HOME=str(evil), USERPROFILE=str(evil), XDG_CONFIG_HOME=str(evil / ".config"),
               NEXUS_CONFIG_DIR=str(evil / ".config" / "nexus"))
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", CHILD, str(lone), str(home), repo],
        capture_output=True, text=True, timeout=60, env=env, check=False,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["advice"] == ["pattern_kill"] and out["text"] == "ci-wait <sha>"
    assert out["telemetry"] is False, "a home named by an environment variable was read"
    assert out["foreign"] == [], out["foreign"]


# ---------------------------------------------------------------------------
# A hook whose helper is missing still exits 0
# ---------------------------------------------------------------------------


def _registered_script_runs() -> list[tuple[str, list[str]]]:
    """(script relative to conexus/hooks/scripts, its argv tail) for every hooks.json registration that runs a script."""
    marker = "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/"
    runs: list[tuple[str, list[str]]] = []
    for entries in json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"].values():
        for entry in entries:
            for hook in entry["hooks"]:
                args = hook.get("args") or []
                for i, arg in enumerate(args):
                    if arg.startswith(marker) and arg.endswith(".py"):
                        runs.append((arg.removeprefix(marker), list(args[i + 1:])))
    return runs


def _uses_helper(rel: str) -> bool:
    return "_audience" in (SCRIPTS / rel).read_text(encoding="utf-8")


def test_every_registered_hook_that_uses_the_audience_helper_exits_zero_when_the_helper_is_absent(
    tmp_path: pathlib.Path,
) -> None:
    """Claude Code treats a crashed hook as a non-blocking error, so a guard that dies on a missing helper is silently
    off. Each registration that reaches the helper is run on a copy of the hook scripts without ``_audience.py``, with
    a minimal payload: it must exit 0 and show no traceback (the git guard has no settings to read, so the seatbelt still runs)."""
    scripts = tmp_path / "scripts"
    shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__", "_audience.py"))
    repo = plain_repo(tmp_path / "repo")
    home = tmp_path / "home"
    home.mkdir()
    payload = {"session_id": "p6-audience", "cwd": repo, "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": "git commit -am x"}, "agent_id": "aworker-p6-1", "agent_type": "general-purpose"}
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "CLAUDE_PROJECT_DIR"}}
    env.update(HOME=str(home), USERPROFILE=str(home), NEXUS_CONFIG_DIR=str(home / "nexus"),
               NX_HOOK_PYTHON=sys.executable, NX_ROUTING_LOG_PATH=str(tmp_path / "route.jsonl"),
               NX_DROPPED_WRITES_LOG_PATH=str(tmp_path / "dropped.jsonl"))
    env.pop("NX_SERVICE_URL", None)
    examined: set[str] = set()
    for rel, tail in _registered_script_runs():
        if not _uses_helper(rel):
            continue
        examined.add(rel)
        done = subprocess.run(
            [sys.executable, str(scripts / rel), *tail], input=json.dumps(payload),
            capture_output=True, text=True, timeout=60, env=env, cwd=repo, check=False,
        )
        assert done.returncode == 0, (rel, tail, done.stderr)
        assert "Traceback" not in done.stderr, (rel, tail, done.stderr)
        if rel == GIT_GUARD:  # the seatbelt does not need the helper: a commit passes, a force push is denied
            assert done.stdout.strip() == "", (rel, done.stdout)
            forced = subprocess.run(
                [sys.executable, str(scripts / rel), *tail],
                input=json.dumps({**payload, "tool_input": {"command": "git push --force"}}),
                capture_output=True, text=True, timeout=60, env=env, cwd=repo, check=False,
            )
            assert json.loads(forced.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny", forced.stdout
    assert len(examined) >= 5, f"only {sorted(examined)} reach the helper: the sweep went blind"
    assert GIT_GUARD in examined, "the git guard is not in the sweep"
