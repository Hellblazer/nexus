# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/claude-tmux-state ``seen <pane id>``: the focus hook's arm (RDR-265 Step 6, nexus-9hs8z.8).

``~/.tmux.conf``'s pane-focus-in hook will call ``claude-tmux-state seen '#{pane_id}'`` (a later bead edits that
file). The arm reads the pane it was given, not ``TMUX_PANE``: it returns unless the pane is ``waiting`` and not yet seen,
sets ``@cc_seen`` to 1 whether or not a session name is found (the tmux dot depends on it), finds the session by walking
the children of the pane's ``pane_pid`` to the first pid with a registry file, bumps ``@cc_post`` by one and starts the
post helper with ``seen`` true, the pane's ``@cc_state`` and ``@cc_since``. These tests reuse Step 4's rig: a real tmux
server on a private socket, a fake helper that records its argv, and a copy of the hook beside it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.scripts.test_claude_tmux_state_post import SESSION, STARTED, Rig, rig  # noqa: F401 -- `rig` is a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")

SINCE = "1700000123"


def _registry_dir(rig: Rig) -> Path:
    return rig.root / "claude" / "sessions"


def _children(pid: str) -> list[str]:
    out = subprocess.run(["pgrep", "-P", pid], capture_output=True, text=True, timeout=10).stdout.split()
    return out


@pytest.fixture
def pane_tree(rig: Rig) -> dict[str, str]:
    """The pane runs ``sh`` with one child, so the walk has a level to descend; the Step 4 registry file (named for the test
    process) is removed, and the test names the file it wants."""
    rig.write_registry(None)
    rig.tmux("respawn-pane", "-k", "-t", rig.pane, "sh -c 'sleep 3600 & wait'")
    deadline = time.monotonic() + 10
    pane_pid = ""
    kids: list[str] = []
    while time.monotonic() < deadline and not kids:
        pane_pid = rig.tmux("display", "-p", "-t", rig.pane, "#{pane_pid}")
        kids = _children(pane_pid) if pane_pid else []
        time.sleep(0.05)
    assert kids, "the pane's shell never started its child"
    return {"pane_pid": pane_pid, "child": kids[0]}


def _name(rig: Rig, pid: str, name: object = SESSION) -> None:
    (_registry_dir(rig) / f"{pid}.json").write_text(json.dumps({"name": name}))


def _waiting_unseen(rig: Rig) -> None:
    rig.put("@cc_state", "waiting")
    rig.put("@cc_since", SINCE)
    rig.unset("@cc_seen")


def _focus(rig: Rig, pane: str | None = None, **env_over: str | None) -> subprocess.CompletedProcess[str]:
    """What the focus hook runs: the arm with the pane id, no payload, ``TMUX_PANE`` whatever the hook had (none by default)."""
    env = dict(rig.env)
    env.pop("TMUX_PANE", None)
    for k, v in env_over.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    done = subprocess.run([str(rig.hook), "seen", pane or rig.pane], stdin=subprocess.DEVNULL, env=env,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    return done


def test_focusing_a_waiting_unseen_pane_sets_seen_and_spawns_once_with_seen_true(rig: Rig, pane_tree) -> None:
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    _focus(rig)
    argv = rig.wait_records(1)[0]["argv"]
    rig.settle()
    assert len(rig.records()) == 1
    assert rig.get("@cc_seen") == "1"
    assert argv[0] == "waiting" and argv[1] == SINCE and argv[2] == "1", argv
    assert argv[3] == rig.pane and argv[5] == SESSION
    assert rig.get("@cc_name") == SESSION
    assert rig.get("@cc_pid") == pane_tree["child"]


def test_the_focus_hook_passes_the_identity_of_the_process_it_found(rig: Rig, pane_tree) -> None:
    """The file is the one the found process's registry names (<pid>.<startedAt>.token), not the test process's."""
    child = pane_tree["child"]
    (_registry_dir(rig) / f"{child}.json").write_text(json.dumps({"name": SESSION, "startedAt": STARTED}))
    rig.write_token({"identity": "i7", "generation": 4}, pid=int(child))
    rig.write_token({"identity": "i99", "generation": 1})  # the test process's own file: not the pane's session
    _waiting_unseen(rig)
    _focus(rig)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == "waiting" and argv[2] == "1" and argv[6:] == ["identity=i7", "generation=4"]


def test_the_name_is_found_on_the_pane_pid_itself_too(rig: Rig, pane_tree) -> None:
    """A pane whose command is ``claude`` has no shell above it: ``pane_pid`` is the session."""
    _name(rig, pane_tree["pane_pid"])
    _waiting_unseen(rig)
    _focus(rig)
    assert rig.wait_records(1)[0]["argv"][5] == SESSION


def test_a_second_focus_spawns_nothing(rig: Rig, pane_tree) -> None:
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    _focus(rig)
    rig.wait_records(1)
    _focus(rig)
    rig.settle()
    assert len(rig.records()) == 1 and rig.get("@cc_post") == "1"


@pytest.mark.parametrize("state", ["working", "held", "needs", None])
def test_a_pane_that_is_not_waiting_spawns_nothing_and_keeps_its_seen_flag(rig: Rig, pane_tree, state) -> None:
    _name(rig, pane_tree["child"])
    if state is None:
        rig.unset("@cc_state")
    else:
        rig.put("@cc_state", state)
    rig.put("@cc_since", SINCE)
    rig.put("@cc_seen", "0")
    _focus(rig)
    rig.settle()
    assert rig.records() == [] and rig.get("@cc_seen") == "0" and rig.get("@cc_post") == ""


@pytest.mark.parametrize("registry", ["none", "null-name", "empty-name"])
def test_a_focus_with_no_session_name_spawns_nothing_and_still_sets_seen(rig: Rig, pane_tree, registry: str) -> None:
    if registry == "null-name":
        _name(rig, pane_tree["child"], None)
    elif registry == "empty-name":
        _name(rig, pane_tree["child"], "")
    _waiting_unseen(rig)
    _focus(rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_seen") == "1", "the tmux dot depends on it, whatever the registry says"
    assert rig.get("@cc_post") == "", "no spawn, so no counter bump"


@pytest.mark.parametrize(("before", "after"), [("", "1"), ("4", "5")])
def test_the_arm_bumps_the_counter_by_exactly_one_and_passes_it_as_the_fifth_argument(
    rig: Rig, pane_tree, before: str, after: str,
) -> None:
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    if before:
        rig.put("@cc_post", before)
    _focus(rig)
    argv = rig.wait_records(1)[0]["argv"]
    assert rig.get("@cc_post") == after and argv[4] == after


def test_the_arm_reads_the_pane_it_was_given_not_tmux_pane(rig: Rig, pane_tree) -> None:
    """The focus call passes the pane id; ``TMUX_PANE`` may be unset or name another pane."""
    other = rig.tmux("split-window", "-d", "-P", "-F", "#{pane_id}", "sleep 3600")
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    _focus(rig, TMUX_PANE=other)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[3] == rig.pane and rig.get("@cc_seen") == "1"
    assert rig.tmux("show", "-p", "-t", other, "-qv", "@cc_seen") == ""


def test_the_arm_never_waits_on_stdin(rig: Rig, pane_tree) -> None:
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    held_open = subprocess.Popen([str(rig.hook), "seen", rig.pane], stdin=subprocess.PIPE, env={
        k: v for k, v in rig.env.items() if k != "TMUX_PANE"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert held_open.wait(timeout=15) == 0
    finally:
        if held_open.poll() is None:
            held_open.kill()
        for stream in (held_open.stdin, held_open.stdout, held_open.stderr):
            if stream:
                stream.close()
    assert len(rig.wait_records(1)) == 1


def test_an_unknown_pane_is_a_quiet_no_op(rig: Rig, pane_tree) -> None:
    """The real pane is waiting and unseen with a name: an arm that fell back to TMUX_PANE or the current pane would mark it."""
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    done = _focus(rig, "%99999", TMUX_PANE=rig.pane)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_seen") == "" and rig.get("@cc_post") == "", "no option of the real pane was set"
    assert done.stdout == "" and done.stderr == ""
    assert _refreshes(rig) == 0


def _refreshes(rig: Rig) -> int:
    log = rig.root / "refresh.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_a_focus_refreshes_the_status_line_once_right_after_the_mark_with_a_name(rig: Rig, pane_tree) -> None:
    _name(rig, pane_tree["child"])
    _waiting_unseen(rig)
    _focus(rig)
    rig.wait_records(1)
    assert _refreshes(rig) == 1


def test_a_focus_refreshes_the_status_line_when_no_post_is_spawned(rig: Rig, pane_tree) -> None:
    """The tmux dot depends on the refresh as much as on @cc_seen: the line this arm replaces did both."""
    _waiting_unseen(rig)  # no registry file: no name, no spawn
    _focus(rig)
    rig.settle()
    assert rig.records() == [] and rig.get("@cc_seen") == "1"
    assert _refreshes(rig) == 1


def test_a_focus_with_a_bad_since_still_refreshes(rig: Rig, pane_tree) -> None:
    _name(rig, pane_tree["child"])
    rig.put("@cc_state", "waiting")
    rig.put("@cc_since", "not-a-number")
    rig.unset("@cc_seen")
    _focus(rig)
    rig.settle()
    assert rig.records() == [] and rig.get("@cc_seen") == "1" and _refreshes(rig) == 1


def test_a_pane_that_is_not_waiting_is_not_refreshed(rig: Rig, pane_tree) -> None:
    rig.put("@cc_state", "working")
    _focus(rig)
    assert _refreshes(rig) == 0
