# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PreCompact checkpoint when ``nx command-context continuation`` does not finish (nexus-od6ju.3).

The checkpoint runs the command under a bound and kills it at the end. These tests pin what survives: the sections that
arrived are kept and the note names the ones that did not; the command is given a budget, checkpoint mode and unbuffered
stdout through its environment; the probe line records where the time went; and the hook stays inside its own budget.

``nx`` and ``gh`` are real programs on ``PATH`` that the hook finds the way it finds the real ones; no part of the hook
is replaced. Its budgets are shrunk so that a hang costs seconds.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests._child_process import pid_alive
from tests._platform import IS_WINDOWS, WINDOWS_SHEBANG, install_windows_exe_fake
from tests._settle import settle

SCRIPT = Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts" / "compact_checkpoint.py"
SID = "11111111-2222-3333-4444-555555555555"
IDENT = "i12"
#: The hook's budgets in these tests: the command's cap, and the whole of pre.
NX_TIMEOUT_S, TOTAL_S = 5.0, 8.0
ALL_SECTIONS = ("working state", "in-progress beads", "uncommitted", "open PRs", "recent commits")

#: The stand-in ``nx``. ``FAKE_CONTINUATION`` picks what ``command-context continuation`` does.
_NX = textwrap.dedent(
    r"""
    import io, json, os, subprocess, sys, time

    args = sys.argv[1:]
    if args[:2] == ["memory", "search"]:
        print("[205] threads/board  (-, 2026-11-02T04:37:32Z)")
    elif args[:2] == ["memory", "get"]:
        print("identity: i12\n## the board\nref: nexus-3lqxv\nstate: building")
    if args[:2] != ["command-context", "continuation"]:
        sys.exit(0)

    mode = os.environ["FAKE_CONTINUATION"]
    with open(os.environ["FAKE_ENV_LOG"], "w", encoding="utf-8") as log:
        json.dump({k: os.environ.get(k) for k in
                   ("NX_CONTINUATION_BUDGET_S", "NX_CONTINUATION_DEADLINE", "NX_CONTINUATION_FOR", "PYTHONUNBUFFERED",
                    "PATH")}, log)
    working = "## Working state\n\n- **cwd:** `/w`\n- **branch:** `feature/x`\n- **HEAD:** `abc1 head`\n\n"
    beads = "### In-progress beads\no nexus-3lqxv a bead\n\n"
    uncommitted = "### Uncommitted\n M a.py\n\n"
    prs = "### Open PRs from this branch\n(none)\n\n"
    commits = "### Recent commits (last 10 on this branch)\nabc1 one commit\n\n"

    def out(text):
        sys.stdout.write(text)
        sys.stdout.flush()

    def err(line):
        print(line, file=sys.stderr, flush=True)

    def child(row):
        err("continuation-child " + json.dumps(row))

    started = 'continuation-started {"at":%.3f}' % time.time()
    if mode == "two-then-hang":
        out(working + uncommitted)
    elif mode == "cut-mid-line":
        out(working + uncommitted + "### Recent com")
    elif mode == "nothing-delivered":
        pass
    elif mode == "behind-a-launcher":  # this process only waits on a child that holds the pipes, as a launcher does
        out(working + uncommitted)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        with open(os.environ["FAKE_CHILD_PID"], "w", encoding="utf-8") as log:
            log.write(str(child.pid))
        child.wait()
    elif mode == "older-nx":  # reads none of the variables: it writes no line and prints its target first
        out("**Target file:** `/w/handoff.md`\n\n**Topic:** a topic\n\n" + working + uncommitted)
    elif mode == "placeholders-then-hang":
        err(started)
        out("## Working state\n\n- **cwd:** `/w`\n- (timed out after 2s)\n\n### Uncommitted\n- (timed out after 5s)\n\n"
            "### Open PRs from this branch\n- (skipped: the time budget ran out)\n\n" + commits
            + "### In-progress beads\n- (bd timed out after 15s)\n\n")
    elif mode == "names-its-child":
        err(started)
        out(working)
        child({"cmd": "bd list", "start": 0.2, "remaining": 2.8})
        child({"cmd": "git status", "start": 0.1, "remaining": 2.9})
        child({"cmd": "git status", "start": 0.1, "remaining": 2.9, "finish": 0.6, "rc": 128})
        child({"cmd": "gh pr list", "start": 0.2, "remaining": 2.8})
        child({"cmd": "gh pr list", "start": 0.2, "remaining": 2.8, "finish": 2.1, "rc": "timeout"})
    elif mode == "many-children":
        err(started)
        out(working)
        child({"cmd": "bd list", "start": 0.2, "remaining": 2.8})
        for n in range(80):
            child({"cmd": "git log", "start": n / 100, "remaining": 3.0, "finish": n / 100 + 0.5, "rc": 0})
    elif mode in ("honours", "finished-then-lingers"):
        err(started)
        out(working + uncommitted + prs + commits + beads)
        err("some warning with a /secret/path")
        err('continuation-timings {"working-state":0.12,"in-progress-beads":1.5,"total":1.9,'
            '"a path /x":1,"note":"text"}')
        if mode == "honours":
            sys.exit(0)
    time.sleep(30)
    """
)


def _install(bindir: Path, name: str, script: str) -> None:
    if IS_WINDOWS:
        install_windows_exe_fake(bindir, name, f"{WINDOWS_SHEBANG}\n{script}")
        return
    path = bindir / name
    path.write_text(f"#!{sys.executable}\n{script}", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture()
def mod(monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("compact_checkpoint_partial_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._load_siblings()  # main() does this inside its guard
    monkeypatch.setattr(module, "_NX_TIMEOUT_S", NX_TIMEOUT_S)
    monkeypatch.setattr(module, "_TOTAL_BUDGET_S", TOTAL_S)
    monkeypatch.setattr(module, "_POINTER_DEADLINE_S", TOTAL_S)  # the pointer has its own tests (test_resume_pointer.py)
    return module


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mod):
    config, claude, bindir, repo = (tmp_path / n for n in ("config", "claude", "bin", "repo"))
    for directory in (config / "identity", claude / "sessions", bindir, repo / ".beads", tmp_path / "no-tools"):
        directory.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, timeout=30)
    (claude / "sessions" / "4242.json").write_text(json.dumps({"pid": 4242, "sessionId": SID, "name": "linda"}), encoding="utf-8")
    (config / "identity" / "4242.1.token").write_text(json.dumps({
        "identity": IDENT, "generation": 1, "token": "tok", "session_id": SID, "session_ids": [SID], "pid": 4242,
        "started_at": 1}), encoding="utf-8")
    _install(bindir, "nx", _NX)
    _install(bindir, "gh", "")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("NX_TOOLS_DIR", str(tmp_path / "no-tools"))  # no installed layout ahead of PATH
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    monkeypatch.setenv("FAKE_ENV_LOG", str(tmp_path / "env.json"))
    monkeypatch.setenv("FAKE_CHILD_PID", str(tmp_path / "child.pid"))
    for name in ("NX_CONTINUATION_BUDGET_S", "NX_CONTINUATION_DEADLINE", "NX_CONTINUATION_FOR", "PYTHONUNBUFFERED"):
        monkeypatch.delenv(name, raising=False)

    class World:
        def pre(self, mode: str) -> tuple[str, float]:
            """The checkpoint's text and the seconds ``pre`` took, run through ``main`` as the hook runs it."""
            monkeypatch.setenv("FAKE_CONTINUATION", mode)
            payload = {"session_id": SID, "hook_event_name": "PreCompact", "trigger": "auto", "cwd": str(repo)}
            monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
            monkeypatch.setattr(sys, "stdout", out := io.StringIO())
            started = time.monotonic()
            assert mod.main(["pre"]) == 0
            elapsed = time.monotonic() - started
            assert out.getvalue() == ""
            return (config / "compact-checkpoints" / f"{SID}.md").read_text(encoding="utf-8"), elapsed

        def probe(self) -> str:
            lines = (config / "logs" / "hook.log").read_text(encoding="utf-8").splitlines()
            return next(ln for ln in reversed(lines) if "probe verb=pre" in ln)

        def grandchild(self) -> int:
            return int((tmp_path / "child.pid").read_text(encoding="utf-8"))

        def child_env(self) -> dict:
            return json.loads((tmp_path / "env.json").read_text(encoding="utf-8"))

    w = World()
    w.repo = repo
    return w


def _note(text: str) -> str:
    notes = [ln for ln in text.splitlines() if ln.startswith("[working state incomplete:")]
    assert len(notes) == 1, text
    return notes[0]


def _named(note: str, kind: str) -> str:
    assert f"{kind}: " in note, note
    return note.split(f"{kind}: ", 1)[1].split(";", 1)[0].rstrip("]")


def test_the_sections_that_arrived_are_kept_and_the_missing_ones_named(world) -> None:
    text, elapsed = world.pre("two-then-hang")
    assert elapsed < TOTAL_S + 1
    assert "- **branch:** `feature/x`" in text and " M a.py" in text
    note = _note(text)
    assert "timed out after" in note
    assert _named(note, "present") == "working state, uncommitted"
    assert _named(note, "missing") == "in-progress beads, open PRs, recent commits"
    assert "working state incomplete" in world.probe()


def test_a_half_written_line_is_not_kept(world) -> None:
    text, _ = world.pre("cut-mid-line")
    assert "### Recent com" not in text and " M a.py" in text
    assert "recent commits" in _named(_note(text), "missing")


def test_a_project_without_beads_is_not_missing_the_beads_section(world) -> None:
    (world.repo / ".beads").rmdir()
    text, _ = world.pre("two-then-hang")
    assert "in-progress beads" not in _note(text)


def test_a_command_cut_off_before_it_printed_leaves_the_note_and_nothing_breaks(world) -> None:
    """Every released ``nx`` line-buffers its stdout, so nothing arriving means nothing was printed yet."""
    text, elapsed = world.pre("nothing-delivered")
    assert elapsed < TOTAL_S + 1
    note = _note(text)
    assert _named(note, "present") == "none" and _named(note, "missing") == ", ".join(ALL_SECTIONS)
    assert "## Threads board entry" in text and "state: building" in text


def test_a_command_that_never_answers_still_leaves_the_board_and_the_checks(world) -> None:
    text, elapsed = world.pre("never")
    assert elapsed < TOTAL_S + 1
    assert "state: building" in text and "## Board checked against the facts" in text and "[checks cut off" not in text
    assert "## Running for this session" in text
    assert _named(_note(text), "present") == "none"


def test_a_grandchild_holding_the_pipes_does_not_hold_the_hook(world) -> None:
    """An installed ``nx`` on Windows is a launcher whose ``python.exe`` holds the pipes: ending the launcher alone
    leaves the read waiting for it, far past the bound."""
    try:
        text, elapsed = world.pre("behind-a-launcher")
        assert elapsed < TOTAL_S + 1
        assert _named(_note(text), "present") == "working state, uncommitted"
        if IS_WINDOWS:
            settle(lambda: pid_alive(world.grandchild()), what="the grandchild the hook's kill should have ended")
    finally:
        try:
            os.kill(world.grandchild(), signal.SIGTERM)
        except OSError:
            pass


def test_a_section_that_only_says_it_ran_out_of_time_is_not_present(world) -> None:
    text, _ = world.pre("placeholders-then-hang")
    note = _note(text)
    assert _named(note, "present") == "recent commits", note
    assert _named(note, "missing") == "working state, in-progress beads, uncommitted, open PRs", note


def test_the_command_is_given_a_budget_checkpoint_mode_and_unbuffered_output(world) -> None:
    before = time.time()
    text, _ = world.pre("honours")
    after = time.time()
    env = world.child_env()
    assert env["NX_CONTINUATION_FOR"] == "checkpoint" and env["PYTHONUNBUFFERED"] == "1"
    budget = float(env["NX_CONTINUATION_BUDGET_S"])
    assert 0 < budget <= NX_TIMEOUT_S - 2
    # the moment the output is wanted by, on the wall clock: the command's startup comes out of its budget
    assert before + budget - 0.01 <= float(env["NX_CONTINUATION_DEADLINE"]) <= after + budget + 0.01
    assert env["PATH"], "the rest of the environment reaches the child"
    assert "working state incomplete" not in text and "abc1 one commit" in text


def test_the_probe_line_says_where_the_time_went(world) -> None:
    world.pre("honours")
    line = world.probe()
    assert 'timings={"working-state":0.12,"in-progress-beads":1.5,"total":1.9}' in line, line
    assert " load=" in line and " continuation_s=" in line and " cwd=primary" in line
    for leaked in ("/secret/path", "/x", "note"):
        assert leaked not in line.split("timings=", 1)[1], leaked


def test_the_probe_line_says_how_long_the_command_took_to_start(world) -> None:
    world.pre("honours")
    startup = world.probe().split("startup_s=", 1)[1].split()[0]
    assert 0 <= float(startup) < NX_TIMEOUT_S, startup


@pytest.mark.parametrize(("mode", "says"), [("older-nx", "older-nx"), ("nothing-delivered", "no-output")])
def test_the_probe_line_tells_an_older_nx_from_a_command_that_never_began(world, mode: str, says: str) -> None:
    world.pre(mode)
    assert f" startup_s={says} " in world.probe(), world.probe()


def test_a_cut_off_run_logs_every_child_and_what_it_was_given(world) -> None:
    world.pre("names-its-child")
    line = world.probe()
    assert "unfinished=bd-list" in line, line
    assert "children=git-status@0.1+0.5:128,gh-pr-list@0.2+1.9:timeout,bd-list@0.2+:?" in line, line
    given = float(line.split(" given_s=", 1)[1].split()[0])
    before = float(line.split(" before_s=", 1)[1].split()[0])
    assert given == NX_TIMEOUT_S and 0 <= before < TOTAL_S - given + 1, line


def test_many_children_do_not_push_the_rest_off_the_probe_line(world) -> None:
    world.pre("many-children")
    line = world.probe()
    for field in (" load=", " startup_s=", " continuation_s=", " given_s=", " before_s=", " cwd=",
                  " unfinished=bd-list", " timings=-", " children=git-log@0.0+0.5:0,"):
        assert field in line, (field, line)


def test_a_command_that_printed_its_timings_is_complete_even_if_it_is_killed(world) -> None:
    """The command writes the timings after its last section, so a process still ending after that has lost nothing."""
    text, _ = world.pre("finished-then-lingers")
    assert "working state incomplete" not in text and "abc1 one commit" in text
