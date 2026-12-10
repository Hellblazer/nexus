# SPDX-License-Identifier: AGPL-3.0-or-later
"""The helper's retry skip, against a real tmux server on a private socket (RDR-265 Step 5, nexus-9hs8z.7).

Every spawn of the state hook (a change, the clear, the seen arm) bumps the pane's ``@cc_post`` and
hands the helper the value it set. Before a retry the helper reads the counter back through the
``TMUX`` variable it inherited and skips the retry when the read succeeds and differs: a newer
spawn has posted, or will, and a retry of the older state would overwrite it. When the read fails
(the pane or the server is gone, which is how a ``SessionEnd`` clear usually looks) or returns
nothing, no newer spawn can be shown, and the helper retries.

The listener changes the pane's counter, or kills the pane or the server, while it answers the
first attempt, so the order is fixed by the test and no clock decides it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from tests.hooks._ssp_harness import Rig, rig  # noqa: F401 -- `rig` is a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the helper is POSIX only (perl, tmux)")

STATES = ["working", "waiting", "held", "needs", "clear"]


@dataclass
class Tmux:
    socket: str
    pane: str
    pane2: str
    tmux_env: str

    def run(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        out = subprocess.run(["tmux", "-L", self.socket, *args], env=env, capture_output=True, text=True, encoding="utf-8", timeout=10)
        return out.stdout.strip()

    def set_post(self, value: int, pane: str | None = None) -> None:
        self.run("set", "-p", "-t", pane or self.pane, "@cc_post", str(value))


@pytest.fixture
def tmux(rig: Rig, monkeypatch) -> Iterator[Tmux]:  # noqa: F811
    if shutil.which("tmux") is None:
        # A host without tmux (chas, where CI's pytest shards run, has none) skips these; a laptop runs them.
        pytest.skip("tmux is not installed on this host: the retry-skip tests need a real tmux server")
    socket = f"nxssp{uuid.uuid4().hex[:10]}"
    clean = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", "new-session", "-d", "-s", "ssp", "-x", "80", "-y", "24",
                    "sleep 3600"], env=clean, check=True, timeout=15)
    try:
        shown = subprocess.run(
            ["tmux", "-L", socket, "display", "-p", "#{pane_id}|#{socket_path},#{pid},0"],
            env=clean, capture_output=True, text=True, encoding="utf-8", check=True, timeout=10,
        ).stdout.strip()
        pane, tmux_env = shown.split("|", 1)
        pane2 = subprocess.run(
            ["tmux", "-L", socket, "split-window", "-d", "-P", "-F", "#{pane_id}", "sleep 3600"],
            env=clean, capture_output=True, text=True, encoding="utf-8", check=True, timeout=10,
        ).stdout.strip()
        monkeypatch.setenv("TMUX", tmux_env)
        rig.engine.script = [(503, {}, 0.0)]  # the first attempt fails, so a retry is in question
        yield Tmux(socket, pane, pane2, tmux_env)
    finally:
        subprocess.run(["tmux", "-L", socket, "kill-server"], env=clean, capture_output=True, timeout=10)


@pytest.mark.parametrize("state", STATES)
def test_a_retry_is_skipped_when_a_newer_spawn_bumped_the_counter(rig: Rig, tmux: Tmux, state: str) -> None:
    tmux.set_post(5)
    rig.engine.on_request = lambda n: tmux.set_post(6) if n == 1 else None
    assert rig.run(state, "1700000000", "0", tmux.pane, "5", "wren s5", *(["600"] if state == "clear" else [])) == 0
    assert len(rig.engine.requests) == 1, "the older state does not overwrite the newer one"
    (line,) = rig.log_lines()
    assert state in line and tmux.pane in line and "given=5" in line and "read=6" in line, line


def test_a_seen_post_that_followed_in_the_same_second_makes_the_older_helper_skip(rig: Rig, tmux: Tmux) -> None:
    """The seen arm bumps the counter as every spawn does; the helper tells the two apart by the counter, not the clock."""
    tmux.set_post(7)
    rig.engine.on_request = lambda n: tmux.set_post(8) if n == 1 else None  # the seen arm's spawn, same second
    assert rig.run("waiting", "1700000000", "0", tmux.pane, "7", "wren s5") == 0
    assert len(rig.engine.requests) == 1 and len(rig.log_lines()) == 1


def test_a_retry_goes_ahead_when_the_counter_is_still_the_one_it_was_given(rig: Rig, tmux: Tmux) -> None:
    tmux.set_post(5)
    assert rig.run("working", "1700000000", "0", tmux.pane, "5", "wren s5") == 0
    assert len(rig.engine.requests) == 2 and rig.log_lines() == []


def test_a_retry_goes_ahead_when_the_pane_has_no_counter(rig: Rig, tmux: Tmux) -> None:
    assert tmux.run("show", "-p", "-t", tmux.pane, "-qv", "@cc_post") == ""
    assert rig.run("working", "1700000000", "0", tmux.pane, "5", "wren s5") == 0
    assert len(rig.engine.requests) == 2


def test_a_retry_goes_ahead_when_the_pane_is_gone(rig: Rig, tmux: Tmux) -> None:
    """After a SessionEnd the clear post's pane is often gone: no newer spawn of it can be shown."""
    tmux.set_post(5, tmux.pane2)
    rig.engine.on_request = lambda n: tmux.run("kill-pane", "-t", tmux.pane2) if n == 1 else None
    assert rig.run("clear", "1700000000", "0", tmux.pane2, "5", "wren s5", "600") == 0
    assert len(rig.engine.requests) == 2, "the show of a missing pane fails, and the helper retries"
    assert rig.log_lines() == []


def test_a_retry_goes_ahead_when_the_server_is_gone(rig: Rig, tmux: Tmux) -> None:
    tmux.set_post(5)
    rig.engine.on_request = lambda n: tmux.run("kill-server") if n == 1 else None
    assert rig.run("clear", "1700000000", "0", tmux.pane, "5", "wren s5", "600") == 0
    assert len(rig.engine.requests) == 2 and rig.log_lines() == []
