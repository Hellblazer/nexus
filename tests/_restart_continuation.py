# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""What the two restart-continuation test files share: the loaded script with its identity faked, the fixtures
and the helpers that drive a restart (nexus-7t5q1)."""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import shlex
import subprocess
from pathlib import Path

import pytest

from tests._restart_fake_clock import fake_clock
from tests._restart_identity import continuation_doc
from tests._restart_launch import launched_command

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "claude-restart-sessions"


def _load():
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_continuation", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def held() -> dict:
    """What `nx identity show --session` answers; a test changes it to change the session's identity."""
    return {"id": "i7", "kind": "seat", "name": "wren", "generation": 3}


@pytest.fixture
def crs(monkeypatch, tmp_path, held):
    module = _load()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # transcripts
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(module, "LOG", tmp_path / "restart.log")
    monkeypatch.setattr(module, "PLAN_DIR", tmp_path / "plans")
    monkeypatch.setattr(module, "SESSIONS", tmp_path / "sessions")
    (tmp_path / "sessions").mkdir()
    # Never this machine's managed settings, user settings or installed plugins.
    monkeypatch.setattr(module, "MANAGED_SETTINGS", (tmp_path / "managed-settings.json",))
    monkeypatch.setattr(module, "USER_SETTINGS", tmp_path / "user-settings.json")
    monkeypatch.setattr(module, "INSTALLED", tmp_path / "installed_plugins.json")
    monkeypatch.setattr(module, "_nx_identity", lambda *a, **_k: subprocess.CompletedProcess(
        a, 0 if held else 1, json.dumps(held) if held else "", "" if held else "unknown_session"))
    monkeypatch.setattr(module, "ensure_seat", lambda _s: "")
    monkeypatch.setattr(module, "wake_resumed", lambda: None)
    monkeypatch.setattr(module, "ASK_DIR", tmp_path)  # a typed ask writes its instructions here
    monkeypatch.setattr(module, "typed_ask", lambda *_a: pytest.fail("the script typed an ask into a pane"))
    return module


def _log(tmp_path: Path) -> str:
    path = tmp_path / "restart.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _session(tmp_path: Path, **extra) -> dict:
    return {"sessionId": "old-sid", "name": "wren", "pid": 111, "pane": "%1", "cwd": str(tmp_path),
            "argv": "claude -n wren", "tmux": "x:@1.%1", **extra}


def _accepted(crs, s: dict) -> str:
    """The session has written its handoff and the script has accepted it; returns its path."""
    path = crs.handoff_path(s)
    crs._cont().ensure_dir(Path(path).parent)
    Path(path).write_text(continuation_doc(crs, s), encoding="utf-8")
    s["continuation"]["sha256"] = crs._cont().file_sha256(path)
    s["handoff_prompts"] = 1
    return path


def _show_fails(crs, monkeypatch) -> None:
    monkeypatch.setattr(crs, "_nx_identity", lambda *a, **_k: subprocess.CompletedProcess(
        a, 1, "", "Error: the engine is not answering (connection refused)"))
    crs.VIEWS.clear()


def _restart_env(crs, monkeypatch, tmp_path) -> list[str]:
    """restart() with no tmux: returns the list the typed launch line lands in; the new session then registers."""
    typed: list[str] = []
    new = {"sessionId": "new-sid", "pid": 999, "kind": "interactive", "tmux": "x:@1.%1"}

    def fake_tmux(*a) -> None:
        if "-l" in a:
            typed.append(launched_command(crs, a[-1]))
            (tmp_path / "sessions" / "new.json").write_text(json.dumps(new), encoding="utf-8")

    monkeypatch.setattr(crs, "tmux", fake_tmux)
    monkeypatch.setattr(crs, "save_draft", lambda *_a: ("", ""))
    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "pane_state", lambda _p: None)
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "auto")
    fake_clock(crs, monkeypatch)
    return typed


def _planned(crs, monkeypatch, tmp_path) -> tuple[dict, Path, str]:
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    crs.arm_continuation(s, path, "")
    monkeypatch.setattr(crs, "PLAN_PATH", "")
    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "")
    return s, plan_file, path


def _from_plan(plan_file: Path, **extra) -> argparse.Namespace:
    return argparse.Namespace(from_plan=str(plan_file), only=[], skip=[], dry_run=False, tmux_session="vibes",
                              verify_timeout=5, **extra)


def _from_plan_box(crs, monkeypatch, tmp_path, sid: str = "new-sid", why: str = "") -> list[str]:
    """revive_plan() with no tmux: returns the launch lines; each launch registers session *sid*, whose start check
    said *why* it did not verify ("" for verified)."""
    monkeypatch.setattr(crs, "check_unavailable", lambda: "")
    windows: list[str] = []
    registered = {"sessionId": sid, "pid": 999, "kind": "interactive", "tmux": "vibes:@2.%9"}

    def tmux_run(*a) -> subprocess.CompletedProcess:
        if a[0] == "new-window":
            windows.append(a[-1])
            (tmp_path / "sessions" / f"new{len(windows)}.json").write_text(json.dumps(registered), encoding="utf-8")
        return subprocess.CompletedProcess(a, 0, "%9\n", "")

    monkeypatch.setattr(crs, "tmux_run", tmux_run)
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)
    monkeypatch.setattr(crs, "_resumed", lambda d, _p, pane: {**d, "pane": pane})
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    monkeypatch.setattr(crs, "verification", lambda *_a, **_k: why)
    fake_clock(crs, monkeypatch)
    return windows


def _launch_line_args(window: str) -> list[str]:
    return shlex.split(window.split(" && ", 1)[1].rsplit(";", 1)[0])


def _entry(plan_file: Path) -> dict:
    return json.loads(plan_file.read_text())["sessions"][0]
