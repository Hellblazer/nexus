# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/claude-tmux-state ``pane-died <pane id>``: the clear for a session that never reached SessionEnd (RDR-265).

A pane whose Claude was killed, or whose pane was closed, runs no SessionEnd hook, so its last ``session/state`` row
(``needs``, an unseen ``waiting``) would stay on the board for its 48-hour retention. A tmux ``pane-died`` hook calls
``claude-tmux-state pane-died '#{hook_pane}'`` instead. The arm runs in the tmux server's process tree, so it has no
``TMUX_PANE``, no stdin and no ancestor to test: it posts ``clear`` (ttl 600) under the pane's ``@cc_name`` only when
``@cc_pid`` is set and that process is gone, then forgets the pane's state options.

The hook event matters. ``pane-died`` fires while the pane still exists (``remain-on-exit`` on), so its options read.
``pane-exited`` fires after the pane is destroyed, and an option read from it returns nothing; ``kill-pane`` fires neither.
The last two tests pin both facts against the tmux on this host. The rig is Step 4's: a real tmux server on a private
socket, a copy of the hook, and a fake helper that records its argv.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from tests.scripts.test_claude_tmux_state_post import SESSION, Rig, rig  # noqa: F401 -- `rig` is a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")


def _dead_pid() -> str:
    """The pid of a child that has exited and been reaped."""
    child = subprocess.Popen(["true"])
    child.wait()
    return str(child.pid)


def _died(rig: Rig, pane: str | None = None, **env_over: str | None) -> subprocess.CompletedProcess[str]:
    """What the pane-died hook runs: the arm with the pane id, no stdin, and no ``TMUX_PANE`` (the server has none)."""
    env = dict(rig.env)
    env.pop("TMUX_PANE", None)
    for k, v in env_over.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    done = subprocess.run([str(rig.hook), "pane-died", pane or rig.pane], stdin=subprocess.DEVNULL, env=env,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    return done


def _lit(rig: Rig, pid: str, name: str = SESSION) -> None:
    """A pane that posted `needs` for a session and has not cleared."""
    rig.write_registry(None)  # at pane death the registry file is gone; the name comes from the pane
    rig.put("@cc_name", name)
    rig.put("@cc_pid", pid)
    rig.put("@cc_state", "needs")
    rig.put("@cc_since", "1700000123")
    rig.put("@cc_cmd", "claude")
    rig.put("@cc_jobs", f"a:{int(time.time())}:agent1")


def test_a_dead_pid_posts_clear_under_the_remembered_name(rig: Rig) -> None:
    _lit(rig, _dead_pid())
    before = int(time.time())
    _died(rig)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == "clear"
    assert before <= int(argv[1]) <= int(time.time())
    assert argv[2] == "0"
    assert argv[3] == rig.pane
    assert argv[5] == SESSION
    assert argv[6:] == ["600"]
    rig.settle()
    assert len(rig.records()) == 1, "one death, one post"


def test_a_live_pid_posts_nothing_and_keeps_the_pane_options(rig: Rig) -> None:
    """The pane died but the Claude that posted is still running (it can have been started elsewhere): not ours to clear."""
    _lit(rig, str(os.getpid()))
    _died(rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_name") == SESSION and rig.get("@cc_pid") == str(os.getpid())
    assert rig.get("@cc_state") == "needs"


def test_no_remembered_name_posts_nothing_and_touches_nothing(rig: Rig) -> None:
    _lit(rig, _dead_pid())
    rig.unset("@cc_name")
    _died(rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_pid") != "" and rig.get("@cc_state") == "needs"


def test_a_registry_file_is_not_a_name_source_for_this_arm(rig: Rig) -> None:
    """The hook is not under Claude, so a registry file that happens to be an ancestor's (here the test process's) must not
    name a post: the pane's @cc_name is the only source."""
    _lit(rig, _dead_pid())
    rig.write_registry({"name": "an-ancestors-name"})
    rig.unset("@cc_name")
    _died(rig)
    rig.settle()
    assert rig.records() == []


def test_no_remembered_pid_posts_nothing(rig: Rig) -> None:
    """A name with no pid cannot be shown to belong to a dead session."""
    _lit(rig, _dead_pid())
    rig.unset("@cc_pid")
    _died(rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_name") == SESSION


@pytest.mark.parametrize("pid", ["not-a-pid", "12 34", "-1"])
def test_a_garbled_pid_posts_nothing(rig: Rig, pid: str) -> None:
    _lit(rig, pid)
    _died(rig)
    rig.settle()
    assert rig.records() == []


def test_the_post_forgets_the_name_the_pid_and_the_state(rig: Rig) -> None:
    _lit(rig, _dead_pid())
    _died(rig)
    rig.wait_records(1)
    for opt in ("@cc_name", "@cc_pid", "@cc_state", "@cc_since", "@cc_cmd", "@cc_jobs"):
        assert rig.get(opt) == "", opt
    assert rig.get("@cc_post") == "1", "@cc_post stays and counts the spawn"


def test_a_second_death_event_does_not_post_again(rig: Rig) -> None:
    _lit(rig, _dead_pid())
    _died(rig)
    _died(rig)
    rig.settle()
    assert len(rig.records()) == 1


def test_a_pane_that_never_posted_posts_nothing(rig: Rig) -> None:
    rig.write_registry(None)
    _died(rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_post") == ""


def test_an_unknown_pane_posts_nothing_and_exits_zero(rig: Rig) -> None:
    _lit(rig, _dead_pid())
    _died(rig, pane="%9999")
    rig.settle()
    assert rig.records() == []


def test_no_pane_argument_posts_nothing_and_never_reads_stdin(rig: Rig) -> None:
    _lit(rig, _dead_pid())
    env = {k: v for k, v in rig.env.items() if k != "TMUX_PANE"}
    # An open pipe nobody writes to: a hook that read stdin would sit here until the timeout.
    r, w = os.pipe()
    try:
        done = subprocess.run([str(rig.hook), "pane-died"], stdin=r, env=env, capture_output=True, text=True, timeout=20)
    finally:
        os.close(r)
        os.close(w)
    assert done.returncode == 0
    rig.settle()
    assert rig.records() == []


def test_no_tmux_on_the_path_posts_nothing_and_exits_zero(rig: Rig) -> None:
    empty = rig.root / "emptybin"
    empty.mkdir()
    _lit(rig, _dead_pid())
    _died(rig, PATH=str(empty))
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_name") == SESSION


# --- the real hook ---------------------------------------------------------------------------


def _hook_command(rig: Rig) -> str:
    return f"run-shell -b '\"{rig.hook}\" pane-died #{{hook_pane}}'"


def _second_pane(rig: Rig, *, remain: bool) -> str:
    """A second window whose process the test can kill, with remain-on-exit as asked; it carries a session that posted."""
    rig.tmux("new-window", "-d", "-t", "s4", "sleep 3600")
    pane = rig.tmux("list-panes", "-s", "-t", "s4", "-F", "#{pane_id}").split()[-1]
    assert pane != rig.pane
    rig.tmux("set", "-w", "-t", pane, "remain-on-exit", "on" if remain else "off")
    for opt, val in (("@cc_name", SESSION), ("@cc_pid", _dead_pid()), ("@cc_state", "needs")):
        rig.tmux("set", "-p", "-t", pane, opt, val)
    return pane


def test_a_real_pane_died_hook_posts_the_clear(rig: Rig) -> None:
    """The server runs the hook with no TMUX_PANE and no stdin; the pane's process is killed under `remain-on-exit on`."""
    rig.write_registry(None)
    rig.tmux("set-hook", "-g", "pane-died", _hook_command(rig))
    pane = _second_pane(rig, remain=True)
    os.kill(int(rig.tmux("display", "-p", "-t", pane, "#{pane_pid}")), 9)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == "clear" and argv[3] == pane and argv[5] == SESSION and argv[6:] == ["600"]
    rig.settle()
    assert len(rig.records()) == 1


def test_pane_exited_cannot_read_the_pane_options_but_pane_died_can(rig: Rig, tmp_path) -> None:
    """Why the arm hangs off pane-died: the pane is already destroyed when pane-exited runs. kill-pane fires neither."""
    log = tmp_path / "events.log"
    for ev in ("pane-died", "pane-exited"):
        rig.tmux("set-hook", "-g", ev, f"run-shell 'echo {ev} \"$(tmux show -p -t #{{hook_pane}} -qv @cc_name)\" >>{log}'")
    died = _second_pane(rig, remain=True)
    exited = _second_pane(rig, remain=False)
    killed = _second_pane(rig, remain=True)
    os.kill(int(rig.tmux("display", "-p", "-t", died, "#{pane_pid}")), 9)
    os.kill(int(rig.tmux("display", "-p", "-t", exited, "#{pane_pid}")), 9)
    rig.tmux("kill-pane", "-t", killed)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (not log.exists() or len(log.read_text().splitlines()) < 2):
        time.sleep(0.05)
    time.sleep(0.5)
    lines = sorted(ln.rstrip() for ln in log.read_text().splitlines())
    assert lines == ["pane-died " + SESSION, "pane-exited"], lines
