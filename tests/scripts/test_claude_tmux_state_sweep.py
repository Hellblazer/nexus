# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/claude-tmux-state sweeps dead sessions' rows on each state change (RDR-265).

A session that ends without SessionEnd (its pane killed, its Claude crashed under a live shell, its pid recycled) leaves
its last ``session/state`` row on the board for the 48-hour retention. tmux fires no hook that covers those paths, so
each post registers its pane's session in a server-global option, ``@cc_reg_<pane id without %>`` = ``<pid> <start>
<name>`` (the start is ``ps -o lstart=`` with whitespace folded to ``_``), and each state change sweeps the registry after
its own post: an entry whose pane is gone, whose pid is dead, or whose pid now has another start time (a recycled pid) is
posted ``clear`` (ttl 600) under its recorded name and the pane id it was recorded for, then forgotten. The rig is Step 4's:
a real tmux server on a private socket, a copy of the hook, and a fake helper that records its argv.

The sweep runs detached (its own session, stdio on /dev/null) and at most once per 30 seconds per tmux server: the hook
stamps ``@cc_sweep_at`` before it starts one, and the sweep sets ``@cc_sweep_end`` when it finishes. Tests move the stamp
(``_due``) instead of waiting, and wait for ``@cc_sweep_end`` instead of sleeping.
"""
from __future__ import annotations

import os
import statistics
import subprocess
import sys
import time

import pytest

from tests.scripts.test_claude_tmux_state_post import SESSION, SITES, Rig, rig  # noqa: F401 -- `rig` is a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")

GHOST = "ghost session"  # a space on purpose: the name is one argument
MAX_CLEARS = 4  # the sweep's bound per run


def _start(pid: int | str) -> str:
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout
    return "_".join(out.split())


def _key(pane: str) -> str:
    return "@cc_reg_" + pane.lstrip("%")


def _reg(rig: Rig, pane: str, pid: int | str, name: str = GHOST, start: str | None = None) -> None:
    # A dead pid has no start time to read now; the entry records the one it had while alive, which the test makes up.
    rig.tmux("set", "-g", _key(pane), f"{pid} {start if start is not None else (_start(pid) or 'Mon_Jan__1_00:00:00_2000')} {name}")


def _entry(rig: Rig, pane: str) -> str:
    return rig.tmux("show", "-gqv", _key(pane))


def _dead_pid() -> int:
    child = subprocess.Popen(["true"])
    child.wait()
    return child.pid


@pytest.fixture
def sleepers():
    procs: list[subprocess.Popen] = []

    def make() -> subprocess.Popen:
        p = subprocess.Popen(["sleep", "3600"])
        procs.append(p)
        return p

    yield make
    for p in procs:
        p.kill()
        p.wait()


def _window(rig: Rig, session: str = "s4") -> str:
    """A new window whose pane runs a shell-like long sleep; returns its pane id."""
    before = set(rig.tmux("list-panes", "-a", "-F", "#{pane_id}").split())
    if session == "s4":
        rig.tmux("new-window", "-d", "-t", "s4", "sleep 3600")
    else:
        rig.tmux("new-session", "-d", "-s", session, "sleep 3600")
    (pane,) = set(rig.tmux("list-panes", "-a", "-F", "#{pane_id}").split()) - before
    return pane


def _panes(rig: Rig) -> set[str]:
    return set(rig.tmux("list-panes", "-a", "-F", "#{pane_id}").split())


def _due(rig: Rig) -> None:
    """Make the next state change sweep: forget the stamp and the last sweep's end."""
    rig.tmux("set", "-gu", "@cc_sweep_at")
    rig.tmux("set", "-gu", "@cc_sweep_end")


def _wait_sweep(rig: Rig, timeout: float = 15.0) -> None:
    """Wait for the detached sweep to finish (it sets @cc_sweep_end last)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if rig.tmux("show", "-gqv", "@cc_sweep_end"):
            return
        time.sleep(0.05)
    raise AssertionError("the sweep did not finish")


def _clears(rig: Rig, expect_total: int) -> list[list[str]]:
    """Wait for `expect_total` helper records and return the argv of the clears among them."""
    got = rig.wait_records(expect_total)
    rig.settle()
    got = rig.records()
    assert len(got) == expect_total, got
    return [r["argv"] for r in got if r["argv"][0] == "clear"]


def _ghost_clear(argv: list[str], pane: str, name: str = GHOST) -> bool:
    return argv[3] == pane and argv[5] == name and argv[6:] == ["600"] and argv[1].isdigit() and argv[2] == "0"


# --- registration -------------------------------------------------------------------------------


def test_a_post_registers_its_pane_with_pid_start_and_name(rig: Rig) -> None:
    SITES["bg"](rig)
    rig.wait_records(1)
    pid = os.getpid()
    assert _entry(rig, rig.pane) == f"{pid} {_start(pid)} {SESSION}"


def test_a_clear_post_does_not_register(rig: Rig) -> None:
    SITES["clear"](rig)
    rig.wait_records(1)
    assert _entry(rig, rig.pane) == ""


def test_session_end_unsets_the_key(rig: Rig) -> None:
    SITES["bg"](rig)
    rig.wait_records(1)
    assert _entry(rig, rig.pane) != ""
    rig.run("clear", "")
    rig.wait_records(2)
    assert _entry(rig, rig.pane) == ""


def test_session_end_after_the_registry_is_gone_unsets_the_key(rig: Rig) -> None:
    SITES["bg"](rig)
    rig.wait_records(1)
    rig.write_registry(None)
    rig.run("clear", "")
    rig.wait_records(2)
    assert _entry(rig, rig.pane) == ""


def test_session_end_that_posts_nothing_leaves_a_foreign_entry_for_the_sweep(rig: Rig) -> None:
    """A crashed session's entry in a pane whose new Claude never posted: SessionEnd posts nothing (the pid is not its
    ancestor) and must not drop the entry, which another pane's sweep then clears."""
    rig.write_registry(None)
    _reg(rig, rig.pane, _dead_pid())
    rig.put("@cc_name", GHOST)
    rig.put("@cc_pid", "999999")
    rig.run("clear", "")
    _wait_sweep(rig)
    rig.settle()
    assert rig.records() == []
    assert _entry(rig, rig.pane) != ""
    other = _window(rig)
    _due(rig)
    rig.write_registry({"name": SESSION})
    rig.put("@cc_state", "waiting")
    rig.run("bg", TMUX_PANE=other)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], rig.pane)
    assert _entry(rig, rig.pane) == ""


# --- the sweep -----------------------------------------------------------------------------------


@pytest.mark.parametrize("site", SITES)
def test_each_site_sweeps_after_its_own_post(rig: Rig, site: str) -> None:
    gone = _window(rig)
    _reg(rig, gone, _dead_pid())
    rig.tmux("kill-pane", "-t", gone)
    SITES[site](rig)
    got = rig.wait_records(2)
    rig.settle()
    got = rig.records()
    assert len(got) == 2
    swept = [r["argv"] for r in got if r["argv"][5] == GHOST]
    own = [r["argv"] for r in got if r["argv"][5] == SESSION]
    assert len(swept) == 1 and len(own) == 1
    assert swept[0][0] == "clear" and _ghost_clear(swept[0], gone)
    assert _entry(rig, gone) == ""


@pytest.mark.parametrize("kill", [("kill-pane",), ("kill-window",), ("kill-session",)], ids=lambda k: k[0])
def test_a_destroyed_pane_is_cleared_by_the_next_state_change_elsewhere(rig: Rig, kill: tuple[str]) -> None:
    gone = _window(rig, "s4" if kill[0] != "kill-session" else "other")
    _reg(rig, gone, _dead_pid())
    rig.tmux(kill[0], "-t", gone)
    assert gone not in _panes(rig)
    SITES["bg"](rig)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)
    assert _entry(rig, gone) == ""


def test_a_pane_gone_with_its_pid_still_alive_is_cleared(rig: Rig, sleepers) -> None:
    """A Claude still handling SIGHUP when its pane was destroyed reads alive: the missing pane decides."""
    child = sleepers()
    gone = _window(rig)
    _reg(rig, gone, child.pid)
    rig.tmux("kill-pane", "-t", gone)
    SITES["bg"](rig)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)


def test_a_claude_killed_under_a_live_shell_is_cleared(rig: Rig, sleepers) -> None:
    child = sleepers()
    pane = _window(rig)
    _reg(rig, pane, child.pid)
    child.kill()
    child.wait()
    SITES["bg"](rig)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], pane)
    assert pane in _panes(rig), "the pane and its shell are untouched"
    assert rig.tmux("show", "-p", "-t", pane, "-qv", "@cc_name") == "", "the dead session is not written onto the pane"
    assert rig.tmux("show", "-p", "-t", pane, "-qv", "@cc_pid") == ""
    assert _entry(rig, pane) == ""


def test_a_recycled_pid_is_cleared_and_the_process_left_alone(rig: Rig, sleepers) -> None:
    child = sleepers()
    pane = _window(rig)
    _reg(rig, pane, child.pid, start="Mon_Jan__1_00:00:00_1990")
    SITES["bg"](rig)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], pane)
    assert child.poll() is None
    assert _entry(rig, pane) == ""


def test_a_live_pid_with_its_start_time_is_never_cleared(rig: Rig, sleepers) -> None:
    child = sleepers()
    live = _window(rig)
    _reg(rig, live, child.pid, name="live session")
    gone = _window(rig)
    _reg(rig, gone, _dead_pid())  # the non-vacuity partner: the sweep ran and cleared this one
    rig.tmux("kill-pane", "-t", gone)
    SITES["bg"](rig)
    argvs = _clears(rig, 2)
    assert [a[5] for a in argvs] == [GHOST]
    assert _entry(rig, live) == f"{child.pid} {_start(child.pid)} live session"


def test_a_start_time_the_host_cannot_read_does_not_condemn_a_live_pid(rig: Rig, sleepers) -> None:
    """The entry records `-` when ps gave no start time: a live pid stays."""
    child = sleepers()
    live = _window(rig)
    _reg(rig, live, child.pid, start="-")
    SITES["bg"](rig)
    rig.wait_records(1)
    _wait_sweep(rig)
    rig.settle()
    assert len(rig.records()) == 1
    assert _entry(rig, live) != ""


def test_a_sweep_with_no_helper_keeps_the_entry_for_the_next_one(rig: Rig) -> None:
    gone = _window(rig)
    _reg(rig, gone, _dead_pid())
    rig.tmux("kill-pane", "-t", gone)
    (rig.root / "conexus" / "hooks" / "scripts" / "session_state_post.py").unlink()
    SITES["bg"](rig)
    _wait_sweep(rig)
    rig.settle()
    assert rig.records() == []
    assert _entry(rig, gone) != ""


def test_a_tmux_that_lists_no_panes_condemns_no_entry(rig: Rig, sleepers) -> None:
    child = sleepers()
    live = _window(rig)
    _reg(rig, live, child.pid)
    rig.write_registry(None)
    rig.put("@cc_state", "working")
    rig.run("waiting", FAKE_NO_PANES="1")
    _wait_sweep(rig)
    rig.settle()
    assert rig.records() == []
    assert _entry(rig, live) != ""


def test_the_sweep_skips_the_current_pane(rig: Rig) -> None:
    """No session name for this hook (so its own post is skipped), a dead entry for the current pane, and a dead entry
    for a gone pane: only the gone pane's is cleared."""
    rig.write_registry(None)
    _reg(rig, rig.pane, _dead_pid(), name="my own ghost")
    gone = _window(rig)
    _reg(rig, gone, _dead_pid())
    rig.tmux("kill-pane", "-t", gone)
    rig.put("@cc_state", "working")
    rig.run("waiting")
    argvs = _clears(rig, 1)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)
    _wait_sweep(rig)
    assert _entry(rig, rig.pane) != ""


def test_with_no_entries_the_sweep_does_nothing(rig: Rig) -> None:
    rig.write_registry(None)
    rig.put("@cc_state", "working")
    rig.run("waiting")
    _wait_sweep(rig)
    rig.settle()
    assert rig.records() == []
    assert "@cc_reg_" not in rig.tmux("show", "-g")


@pytest.mark.parametrize("value", ["garbage", "12345", "abc start some name", "12345 start", "0 start some name", ""])
def test_a_malformed_entry_is_dropped_without_a_post(rig: Rig, value: str) -> None:
    rig.tmux("set", "-g", "@cc_reg_9001", value)
    assert "@cc_reg_9001" in rig.tmux("show", "-g")
    rig.write_registry(None)
    rig.put("@cc_state", "working")
    rig.run("waiting")
    _wait_sweep(rig)
    rig.settle()
    assert rig.records() == []
    assert "@cc_reg_9001" not in rig.tmux("show", "-g")


def test_a_run_clears_at_most_four_entries_and_the_next_run_the_rest(rig: Rig) -> None:
    for i in range(6):
        _reg(rig, f"%{9001 + i}", _dead_pid(), name=f"ghost {i}")
    SITES["bg"](rig)
    rig.wait_records(1 + MAX_CLEARS)
    _wait_sweep(rig)
    rig.settle()
    assert len(rig.records()) == 1 + MAX_CLEARS
    left = [i for i in range(6) if _entry(rig, f"%{9001 + i}")]
    assert len(left) == 2
    _due(rig)
    SITES["bg"](rig)  # bg runs the transition only when the state is not working: SITES["bg"] resets it
    rig.wait_records(2 + MAX_CLEARS + 2)
    rig.settle()
    cleared = sorted(r["argv"][5] for r in rig.records() if r["argv"][0] == "clear")
    assert cleared == [f"ghost {i}" for i in range(6)]


def test_the_sweep_never_reads_stdin(rig: Rig) -> None:
    """`need` is run by hand and never reads stdin; an open pipe nobody writes to would hold a hook that did."""
    gone = _window(rig)
    _reg(rig, gone, _dead_pid())
    rig.tmux("kill-pane", "-t", gone)
    rig.put("@cc_state", "waiting")
    env = dict(rig.env)
    r, w = os.pipe()
    try:
        done = subprocess.run([str(rig.hook), "need"], stdin=r, env=env, capture_output=True, text=True, timeout=20)
    finally:
        os.close(r)
        os.close(w)
    assert done.returncode == 0, done.stderr
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)


def test_a_second_sweep_finds_the_key_already_gone(rig: Rig) -> None:
    """Concurrent sweeps can both read an entry before either unsets it and both post the same idempotent clear; run one
    after the other, the second finds the key gone."""
    gone = _window(rig)
    _reg(rig, gone, _dead_pid())
    rig.tmux("kill-pane", "-t", gone)
    for _ in range(2):
        _due(rig)
        rig.put("@cc_state", "waiting")
        SITES["bg"](rig)
        _wait_sweep(rig)
    rig.wait_records(3)
    rig.settle()
    assert len([r for r in rig.records() if r["argv"][5] == GHOST]) == 1


# --- a new session in the same pane ------------------------------------------------------------------


@pytest.mark.parametrize(
    "old_pid,old_start,old_name,old_clear",
    [
        ("dead", None, GHOST, True),
        ("live", "Mon_Jan__1_00:00:00_1990", GHOST, True),
        ("dead", None, SESSION, False),
        ("live", None, GHOST, False),
    ],
    ids=["dead-pid", "recycled-pid", "same-name", "old-session-alive"],
)
def test_a_new_session_in_a_pane_clears_the_old_one_only_when_it_is_gone_and_other(
    rig: Rig, sleepers, old_pid: str, old_start: str | None, old_name: str, old_clear: bool
) -> None:
    pid = _dead_pid() if old_pid == "dead" else sleepers().pid
    _reg(rig, rig.pane, pid, name=old_name, start=old_start)
    SITES["bg"](rig)
    total = 2 if old_clear else 1
    argvs = _clears(rig, total)
    if old_clear:
        assert len(argvs) == 1 and _ghost_clear(argvs[0], rig.pane, old_name)
    else:
        assert argvs == []
    assert _entry(rig, rig.pane) == f"{os.getpid()} {_start(os.getpid())} {SESSION}"


# --- once per 30 seconds, and detached ---------------------------------------------------------------


def _ghost_on_a_gone_pane(rig: Rig, name: str = GHOST) -> str:
    gone = _window(rig)
    _reg(rig, gone, _dead_pid(), name=name)
    rig.tmux("kill-pane", "-t", gone)
    return gone


def test_a_second_state_change_inside_30_seconds_does_not_sweep_and_a_due_one_does(rig: Rig) -> None:
    _ghost_on_a_gone_pane(rig, "ghost one")
    SITES["bg"](rig)
    _clears(rig, 2)
    stamp = rig.tmux("show", "-gqv", "@cc_sweep_at")
    assert stamp.isdigit() and abs(int(stamp) - time.time()) < 10
    second = _ghost_on_a_gone_pane(rig, "ghost two")
    SITES["bg"](rig)
    rig.wait_records(3)  # the own post of the second change
    _wait_sweep(rig)
    rig.settle()
    assert rig.tmux("show", "-gqv", "@cc_sweep_at") == stamp, "a skipped sweep leaves the stamp alone"
    assert len(rig.records()) == 3 and _entry(rig, second) != "", "no sweep ran"
    rig.tmux("set", "-g", "@cc_sweep_at", str(int(time.time()) - 31))
    rig.tmux("set", "-gu", "@cc_sweep_end")
    SITES["bg"](rig)
    got = rig.wait_records(5)
    assert sorted(r["argv"][5] for r in got if r["argv"][0] == "clear" and r["argv"][5].startswith("ghost")) == [
        "ghost one", "ghost two"]
    assert _ghost_clear([r["argv"] for r in got if r["argv"][5] == "ghost two"][0], second, "ghost two")


@pytest.mark.parametrize("age,due", [(25, False), (31, True), (-3600, True)], ids=["25s-old", "31s-old", "in-the-future"])
def test_the_stamp_decides_whether_a_state_change_sweeps(rig: Rig, age: int, due: bool) -> None:
    gone = _ghost_on_a_gone_pane(rig)
    rig.tmux("set", "-g", "@cc_sweep_at", str(int(time.time()) - age))
    SITES["bg"](rig)
    if due:
        argvs = _clears(rig, 2)
        assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)
    else:
        rig.wait_records(1)
        rig.settle()
        assert len(rig.records()) == 1 and _entry(rig, gone) != ""


@pytest.mark.parametrize("stamp", ["oops", "12abc", "-5", ""])
def test_a_garbled_stamp_is_due(rig: Rig, stamp: str) -> None:
    gone = _ghost_on_a_gone_pane(rig)
    rig.tmux("set", "-g", "@cc_sweep_at", stamp)
    SITES["bg"](rig)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)


def test_the_sweep_runs_detached_and_the_hook_does_not_wait_for_it(rig: Rig, tmp_path) -> None:
    """tmux's list-panes answers after 4 s; the hook returns long before, in another process group than the sweep's, and the
    stamp is already set while the sweep is still running."""
    gone = _ghost_on_a_gone_pane(rig)
    log = tmp_path / "panes.log"
    t = time.monotonic()
    rig.put("@cc_state", "waiting")
    rig.run("bg", FAKE_PANES_LOG=str(log), FAKE_PANES_DELAY="4")
    elapsed = time.monotonic() - t
    assert elapsed < 3.0, f"the hook waited for the sweep ({elapsed:.1f} s)"
    assert rig.tmux("show", "-gqv", "@cc_sweep_at") != ""
    assert rig.tmux("show", "-gqv", "@cc_sweep_end") == "", "the sweep was still running when the hook returned"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (log.exists() and log.read_text().split()):
        time.sleep(0.05)
    groups = log.read_text().split()
    assert groups, "the sweep never listed the panes"
    assert int(groups[0]) != os.getpgrp(), "the sweep shares the hook's process group"
    _wait_sweep(rig)
    argvs = _clears(rig, 2)
    assert len(argvs) == 1 and _ghost_clear(argvs[0], gone)


# --- return time -----------------------------------------------------------------------------------


def test_return_time_baseline_due_and_not_due_is_recorded(rig: Rig, sleepers, capsys: pytest.CaptureFixture[str]) -> None:
    """Each run posts (the fake helper blocks); the medians go to the bead, not a bound. `due` starts a detached sweep over
    3 live entries on every run, `not due` finds the stamp fresh."""
    for _ in range(3):
        _reg(rig, _window(rig), sleepers().pid, name="live session")

    def runs(n: int, *, due: bool) -> float:
        times = []
        for _ in range(n):
            rig.put("@cc_state", "working")
            if due:
                _due(rig)
            else:
                rig.tmux("set", "-g", "@cc_sweep_at", str(int(time.time())))
            t = time.monotonic()
            rig.run("waiting")
            times.append(time.monotonic() - t)
        return statistics.median(times) * 1000

    not_due = runs(15, due=False)
    due = runs(15, due=True)
    rig.wait_records(30)
    with capsys.disabled():
        print(  # noqa: T201
            f"\nclaude-tmux-state post path with 3 live entries: median {not_due:.0f} ms sweep not due, "
            f"{due:.0f} ms sweep due ({sys.platform}, {os.uname().nodename})"
        )
