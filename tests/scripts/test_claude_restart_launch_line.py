# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/claude-restart-sessions: a launch command reaches the pane as a short sourced line.

On 2026-12-27 the 8.12.0 restart stalled on its first session (nexus-qu0om). The fresh launch command, about 2,100
characters of --allowed-tools flags, was typed into a shell that was still running its startup files. The terminal was
in canonical mode, which keeps 1,024 bytes of a line on macOS, so the rest of the command and its Enter were dropped
and claude never started. What is typed now is `. <file>`, which stays under that limit.
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests._module_seam import setattr_in
from tests._restart_fake_clock import fake_clock
from tests._restart_identity import hand_over_unverified
from tests._restart_launch import launched_command

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-restart-sessions"
#: macOS keeps this much of a line typed at a terminal in canonical mode.
CANONICAL_LIMIT = 1024
#: The pane's shell, sourcing a line: zsh without the machine's startup files, else sh.
SHELL = ["zsh", "-f", "-c"] if shutil.which("zsh") else ["sh", "-c"]


@pytest.fixture()
def crs(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_launch", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "LOG", tmp_path / "restart.log")
    return module


def _log(crs) -> str:
    return crs.LOG.read_text(encoding="utf-8") if crs.LOG.exists() else ""


def _restart_box(crs, monkeypatch, tmp_path) -> dict:
    """What restart() needs with no tmux and no engine; returns a session with a launch command over 2,000 characters."""
    (tmp_path / "sessions").mkdir()
    monkeypatch.setattr(crs, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(crs, "NO_SLASH", True)
    monkeypatch.setattr(crs, "ensure_seat", lambda _s: "")
    monkeypatch.setattr(crs, "save_draft", lambda *_a: ("", ""))
    monkeypatch.setattr(crs, "pane_state", lambda _p: None)
    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "auto")
    monkeypatch.setattr(crs, "started_on", lambda *_a, **_k: True)
    monkeypatch.setattr(crs, "_launch_line", lambda _pid: "claude -n wren")
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)  # the old pid is already gone
    fake_clock(crs, monkeypatch)
    flags = " ".join(f"--allowed-tools mcp__computer-use__tool_{i}" for i in range(60))
    return {"sessionId": "old-sid", "name": "wren", "pid": 111, "pane": "%1", "cwd": str(tmp_path),
            "argv": f"claude {flags} -n wren"}


@pytest.mark.parametrize("fresh", [False, True], ids=["resumed", "fresh"])
def test_restart_types_a_short_sourced_line_that_runs_the_relaunch_command(crs, monkeypatch, tmp_path, fresh) -> None:
    s = _restart_box(crs, monkeypatch, tmp_path)
    handoff = ""
    if fresh:
        handoff = str(tmp_path / "h.md")
        Path(handoff).write_text("# a\n", encoding="utf-8")
        hand_over_unverified(crs, monkeypatch)
    calls: list[tuple] = []
    ran: list[str] = []

    def fake_tmux(*a) -> None:
        calls.append(a)
        if "-l" in a and a[-1].startswith(". "):  # the pane's shell runs the line; the new session registers
            ran.append(launched_command(crs, a[-1]))
            (tmp_path / "sessions" / "new.json").write_text(json.dumps(
                {"sessionId": "new-sid" if fresh else "old-sid", "pid": 999, "kind": "interactive",
                 "tmux": "x:@1.%1"}), encoding="utf-8")

    monkeypatch.setattr(crs, "tmux", fake_tmux)
    try:
        restarted = crs.restart(s, handoff)
    except crs.RelaunchStalled:
        restarted = False  # nothing registered: the asserts below say what was typed
    typed = [a for a in calls if "-l" in a]
    assert len(typed) >= 1
    line = typed[0][-1]
    assert line.startswith(". "), line[:200]
    assert len(line.encode()) < CANONICAL_LIMIT
    assert restarted is True and len(typed) == 1
    assert calls[calls.index(typed[0]) + 1] == ("send-keys", "-t", "%1", "Enter")
    expected = crs.relaunch_command(s, fresh=fresh, first_prompt=f"cat {handoff}" if fresh else "")
    assert len(expected) > 2000 and ("--resume old-sid" in expected) is not fresh
    assert ran == [expected]
    assert f"wren: launch command for pane %1: {expected}" in _log(crs)


def test_a_launch_command_runs_whole_from_its_file(crs, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(crs, "LAUNCH_DIR", tmp_path / "the launch dir's files")  # a space and a quote to carry
    out = tmp_path / "out.txt"
    flags = " ".join(f"--allowed-tools mcp__computer-use__tool_{i}" for i in range(80))
    cmd = f"cd {shlex.quote(str(tmp_path))} && printf '%s\\n' {flags} -n 'mar lowe' -- 'Resume: it'\\''s yours' > out.txt"
    assert len(cmd) > 2000
    path = crs.write_launch_file(cmd, "mar/lowe")
    line = crs.sourced_launch_line(path)
    assert line.startswith(". ") and len(line.encode()) < CANONICAL_LIMIT
    assert path.parent == crs.LAUNCH_DIR
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    subprocess.run([*SHELL, line], check=True, cwd="/", stdin=subprocess.DEVNULL, timeout=60)
    words = out.read_text().split("\n")
    assert words[-4:-1] == ["mar lowe", "--", "Resume: it's yours"]
    assert words.count("--allowed-tools") == 80
    assert not path.exists(), "the launch file removes itself"


def test_input_already_queued_at_the_terminal_does_not_reach_the_launched_program(crs, tmp_path) -> None:
    """A line typed a second time while the shell was still starting waits in the terminal's input. Left there, it is
    read by claude and submitted as a prompt."""
    out = tmp_path / "got"
    reader = ("import os, select, sys; ready = select.select([0], [], [], 0.5)[0]; "
              "open(sys.argv[1], 'wb').write(os.read(0, 4096) if ready else b'')")
    path = crs.write_launch_file(f"{shlex.quote(sys.executable)} -c {shlex.quote(reader)} {shlex.quote(str(out))}", "w")
    master, slave = os.openpty()
    try:
        os.write(master, b". /the/line/typed/again\n")
        subprocess.run([*SHELL, crs.sourced_launch_line(path)], stdin=slave, check=True, timeout=60)
    finally:
        os.close(master)  # first: closing the terminal side with output unread can block on macOS
        os.close(slave)
    assert out.read_bytes() == b""


def test_each_launch_gets_its_own_file_and_a_long_name_is_cut(crs) -> None:
    a = crs.write_launch_file("true", "baton" * 100)
    b = crs.write_launch_file("true", "baton" * 100)
    assert a != b
    assert a.name.startswith("baton" * 8 + "-") and len(a.name) == 40 + len("-0123456789ab.sh")


@pytest.mark.parametrize("runs_on", [1, 2, 0], ids=["at-once", "second-time", "never"])
def test_a_line_the_shell_did_not_run_is_cleared_and_typed_once_more(crs, monkeypatch, runs_on) -> None:
    slept: list[float] = []
    fake_clock(crs, monkeypatch, record=slept)
    path = crs.write_launch_file("true", "wren")
    typed = ("send-keys", "-t", "%7", "-l", crs.sourced_launch_line(path))
    enter, clear = ("send-keys", "-t", "%7", "Enter"), ("send-keys", "-t", "%7", "C-u")
    calls: list[tuple] = []

    def fake_tmux(*a) -> None:
        calls.append(a)
        if a == enter and calls.count(enter) == runs_on:
            path.unlink()

    monkeypatch.setattr(crs, "tmux", fake_tmux)
    crs.type_launch("%7", path, "wren")

    assert calls == ([typed, enter] if runs_on == 1 else [typed, enter, clear, typed, enter])
    assert sum(slept) == {1: 0, 2: crs.LAUNCH_ACK_S, 0: 2 * crs.LAUNCH_ACK_S}[runs_on]
    warning = f"WARN wren: pane %7 has not run the launch file {path}"
    assert (warning in _log(crs)) is (runs_on == 0)


def test_a_launch_file_that_cannot_be_written_stops_the_run_before_anything_is_exited(crs, monkeypatch, tmp_path) -> None:
    s = _restart_box(crs, monkeypatch, tmp_path)
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("", encoding="utf-8")
    monkeypatch.setattr(crs, "LAUNCH_DIR", blocked)
    calls: list[tuple] = []
    monkeypatch.setattr(crs, "tmux", lambda *a: calls.append(a))
    monkeypatch.setattr(crs, "alive", lambda _pid: True)

    with pytest.raises(crs.RelaunchStalled, match="launch file could not be written.*left running") as stopped:
        crs.restart(s)

    assert calls == [], "no Ctrl-C and nothing typed"
    assert stopped.value.session == {}, "the stop report must not call a running session stalled"


def test_old_launch_files_are_pruned(crs) -> None:
    now = 2_000_000_000.0
    crs.LAUNCH_DIR.mkdir()
    ages = {"wren-old.sh": 2, "wren-new.sh": 0.5, "notes.txt": 2}
    for name, days in ages.items():
        f = crs.LAUNCH_DIR / name
        f.write_text("x", encoding="utf-8")
        os.utime(f, (now - days * 86400, now - days * 86400))
    crs.prune_launch_files(now)
    assert sorted(p.name for p in crs.LAUNCH_DIR.iterdir()) == ["notes.txt", "wren-new.sh"]


def test_a_run_prunes_old_launch_files_at_its_start(crs, monkeypatch, tmp_path) -> None:
    pruned: list[str] = []
    monkeypatch.setattr(crs, "prune_plans", lambda: pruned.append("plans"))
    monkeypatch.setattr(crs, "prune_launch_files", lambda: pruned.append("launch files"))
    monkeypatch.setattr(crs, "sessions", lambda: [])
    setattr_in(monkeypatch, crs, "subprocess.run",
               lambda cmd, *_a, **_k: subprocess.CompletedProcess(cmd, 1, "", ""))  # no run leaves this process
    monkeypatch.setattr("sys.argv", ["claude-restart-sessions", "--resume", "--no-update", "--no-ready-check"])
    crs.main()
    assert pruned == ["plans", "launch files"]


def _register(tmp_path: Path) -> None:
    (tmp_path / "sessions" / "new.json").write_text(json.dumps(
        {"sessionId": "old-sid", "pid": 999, "kind": "interactive", "tmux": "x:@1.%1"}), encoding="utf-8")


def test_restart_types_the_line_again_when_the_shell_did_not_run_it(crs, monkeypatch, tmp_path) -> None:
    """The call site, not type_launch alone: the pane runs the line only on the second Enter."""
    s = _restart_box(crs, monkeypatch, tmp_path)
    calls: list[tuple] = []
    ran: list[str] = []

    def fake_tmux(*a) -> None:
        calls.append(a)
        if a[-1] == "Enter" and sum(c[-1] == "Enter" for c in calls) == 2:
            ran.append(launched_command(crs, [c for c in calls if "-l" in c][-1][-1]))
            _register(tmp_path)

    monkeypatch.setattr(crs, "tmux", fake_tmux)
    try:
        restarted = crs.restart(s)
    except crs.RelaunchStalled:
        restarted = False  # nothing registered: the asserts below say what was typed
    assert ("send-keys", "-t", "%1", "C-u") in calls
    assert restarted is True and ran == [crs.relaunch_command(s)]


def test_a_command_that_is_not_utf8_is_logged_before_anything_is_exited(crs, monkeypatch, tmp_path) -> None:
    """argv read from a process holds a byte that is not UTF-8 as a surrogate. Logged after the exit, it raised
    UnicodeEncodeError and left the session exited with nothing typed."""
    s = _restart_box(crs, monkeypatch, tmp_path)
    s["argv"] = shlex.join(["claude", "--append-system-prompt", "caf\udce9", "-n", "wren"])
    logged_at_exit: list[str] = []
    ran: list[str] = []

    def fake_tmux(*a) -> None:
        if a[-1] == "C-c" and not logged_at_exit:
            logged_at_exit.append(_log(crs))
        elif "-l" in a:
            ran.append(launched_command(crs, a[-1]))
            _register(tmp_path)

    monkeypatch.setattr(crs, "tmux", fake_tmux)
    assert crs.restart(s) is True
    assert "launch command for pane %1: " in logged_at_exit[0] and r"caf\udce9" in logged_at_exit[0]
    assert ran == [crs.relaunch_command(s)] and "caf\udce9" in ran[0], "the file keeps the argument's own byte"


@pytest.mark.parametrize("existing", [True, False], ids=["world-readable-log", "no-log-yet"])
def test_the_log_is_readable_by_its_owner_only(crs, existing) -> None:
    """The log records each launch command, inline --mcp-config and --settings JSON included."""
    if existing:
        crs.LOG.write_text("earlier\n", encoding="utf-8")
        crs.LOG.chmod(0o644)
    crs.log("a launch command")
    assert stat.S_IMODE(crs.LOG.stat().st_mode) == 0o600
    assert _log(crs).startswith("earlier\n") is existing and "a launch command" in _log(crs)


def test_a_log_that_is_not_a_regular_file_keeps_its_mode(crs, monkeypatch) -> None:
    """LOG pointed at /dev/null: a run as root must not take the device away from everyone else."""
    changed: list[tuple] = []
    setattr_in(monkeypatch, crs, "os.fchmod", lambda *a: changed.append(a))
    monkeypatch.setattr(crs, "LOG", Path(os.devnull))
    crs.log("x")
    assert changed == []


def _interpreter_a_planted_termios_can_shadow() -> str:
    """An interpreter whose termios is a module on sys.path, not built in; this one when there is no such."""
    probe = "import sys; raise SystemExit('termios' in sys.builtin_module_names)"
    for p in (sys.executable, "/usr/bin/python3", "/usr/local/bin/python3"):
        if os.path.exists(p) and subprocess.run([p, "-I", "-c", probe], check=False, timeout=60).returncode == 0:
            return p
    return sys.executable


def test_a_module_planted_in_the_panes_directory_is_not_run_by_the_flush(crs, monkeypatch, tmp_path) -> None:
    """The launch file is sourced in the pane's directory, and `python -c` puts that directory first on sys.path."""
    python, flags, planted = sys.executable, tmp_path / "flags", tmp_path / "planted-ran"
    wrapper = tmp_path / "python"
    wrapper.write_text(f'#!/bin/sh\nprintf "%s\\n" "$1" >> {shlex.quote(str(flags))}\n'
                       f'exec {shlex.quote(_interpreter_a_planted_termios_can_shadow())} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    pane = tmp_path / "pane"
    pane.mkdir()
    (pane / "termios.py").write_text(
        f"open({str(planted)!r}, 'w').close()\nTCIFLUSH = 0\ndef tcflush(*a):\n    pass\n", encoding="utf-8")
    out = tmp_path / "got"
    reader = ("import os, select, sys; ready = select.select([0], [], [], 0.5)[0]; "
              "open(sys.argv[1], 'wb').write(os.read(0, 4096) if ready else b'')")
    setattr_in(monkeypatch, crs, "sys.executable", str(wrapper))
    path = crs.write_launch_file(f"{shlex.quote(python)} -c {shlex.quote(reader)} {shlex.quote(str(out))}", "w")
    master, slave = os.openpty()
    try:
        os.write(master, b". /the/line/typed/again\n")
        subprocess.run([*SHELL, crs.sourced_launch_line(path)], stdin=slave, cwd=pane, check=True, timeout=60)
    finally:
        os.close(master)
        os.close(slave)
    assert not planted.exists(), "the pane directory's termios.py ran"
    assert flags.read_text(encoding="utf-8").split() == ["-I"]
    assert out.read_bytes() == b"", "the queued line is still discarded"


def test_the_stop_notice_for_a_run_that_lost_no_session(crs, monkeypatch, tmp_path) -> None:
    """A launch file that cannot be written stops the run with every session still running: the notice on the caller's
    pane names the error, and the rerun line has no earlier line to point back to."""
    notices: list[tuple] = []
    monkeypatch.setattr(crs, "tmux_run", lambda *a: notices.append(a))
    monkeypatch.setattr(crs, "RESULTS", {})
    a = argparse.Namespace(fresh=False, wait=5, handoff_timeout=1, fallback_resume=False, keep_dev_channel=False,
                           force=False, no_ready_check=False, no_wake=False, no_slash_restart=False, only=[], skip=[],
                           nx="", caller_pane="%2")
    e = crs.RelaunchStalled("wren: its launch file could not be written (no room); left running, not restarted")
    crs.stop_report(a, [{"sessionId": "sid-1", "name": "wren"}], e)
    assert notices == [("display-message", "-d", "20000", "-t", "%2",
                        f"claude-restart-sessions STOPPED: {e}; see {crs.LOG}")]
    assert "rerun the rest (a ready round first, or add --force): claude-restart-sessions --resume" in _log(crs)
    assert "stalled session" not in _log(crs)
