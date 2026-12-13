# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/claude-tmux-state keeps a session red while the board holds an open ask for it (nexus-9hs8z).

Sam, 2026-12-13: red from the moment a session has an unanswered ask or needs_sam on the board, blocking or not, and red across
turns until the ask is answered or removed; holds stay yellow. ``need`` by hand lives in the per-turn flag ``@cc_bg``, which the
next turn wipes, so the detached sweep reads the board (``nx ask list --json`` for the structured asks, the threads entries for
``needs_sam:`` lines), at most once per 60 s per tmux server, and keeps a server-global option per session with an open need.
A Stop whose session has the option set shows needs; the read also moves the session's idle panes to needs and, when the need
goes, back.

The rig is the post tests': a real tmux server on a private socket, a copy of the hook and a fake post helper. Its ``nx`` is a
fake that answers from fixture files (``_ask``, ``_thread``), logs every call and can be held or made to fail. The board read
runs here as ``claude-tmux-state sweep-run <pane>`` in the foreground (the verb the detached sweep runs), with ``@cc_board_at``
forgotten each time a test wants a read; the detached start is tested where it matters (the hook never waits for nx).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.scripts.test_claude_tmux_state_post import SESSION, Rig, rig  # noqa: F401 -- `rig` is a fixture
from tests.scripts.test_claude_tmux_state_sweep import _reg, _start, _window

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")

OTHER = "other session"
GROUPS = ("interrupt", "batch", "quiet", "conditional")
# What `nx ask list --json` folds into a legacy thread's needs_sam for a hold: the board's own parser puts waiting_on prose there.
HOLD_LEGACY = {
    "session": SESSION, "thread": "RDR-247 one index per row", "age": "25 min ago", "refs": [],
    "needs_sam": 'waiting on: hold (Sam 2026-11-12, "keep both indexes, wait for RDR-229")',
}


def _hex(name: str) -> str:
    return name.encode().hex()


def _need_key(name: str) -> str:
    return "@cc_need_" + _hex(name)


def _ask(rig: Rig, *entries: str, group: str = "interrupt", legacy: list[dict] | None = None) -> None:
    """The `nx ask list --json` answer: one structured ask per entry (session name) in `group`; every group is present."""
    body = {g: [] for g in (*GROUPS, "answered")}
    body[group] = [{"ref": f"{e}/q", "id": "q", "entry": e, "identity": "i1", "question": "which?"} for e in entries]
    body["legacy"] = legacy or []
    (rig.root / "nx-ask.json").write_text(json.dumps(body), encoding="utf-8")
    (rig.root / "nx-threads").mkdir(exist_ok=True)


def _thread(rig: Rig, name: str, text: str) -> None:
    (rig.root / "nx-threads").mkdir(exist_ok=True)
    (rig.root / "nx-threads" / name).write_text(text, encoding="utf-8")


def _nx_calls(rig: Rig, prefix: str = "") -> list[str]:
    log = rig.root / "nx.log"
    return [ln for ln in (log.read_text().splitlines() if log.exists() else []) if ln.startswith(prefix)]


def _board(rig: Rig, *, due: bool = True, **env_over: str) -> None:
    """One board read, now, in the foreground: the verb the detached sweep runs. `due` forgets the 60 s stamp."""
    if due:
        rig.tmux("set", "-gu", "@cc_board_at")
    env = {**rig.env, **env_over}
    subprocess.run([str(rig.hook), "sweep-run", rig.pane], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                   check=True)


def _idle(rig: Rig) -> None:
    """A session in its pane that finished a turn: working (which registers and names it), then waiting. The sweep stamp is
    set first, so no detached sweep starts and reads the board behind the test's back; the tests that want one clear it."""
    rig.tmux("set", "-g", "@cc_sweep_at", str(int(time.time())))
    rig.put("@cc_state", "waiting")
    rig.run("bg")
    rig.run("waiting")
    assert rig.get("@cc_state") == "waiting"


def _later_turn(rig: Rig) -> None:
    """A turn nobody typed (a cron tick, a peer's mail): a tool runs, then Stop."""
    rig.run("bg")
    assert rig.get("@cc_state") == "working"
    rig.run("waiting")


def _posted(rig: Rig, state: str, pane: str | None = None, timeout: float = 15.0) -> list[str]:
    """The argv of a helper record for `state` (and `pane`), waited for."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for rec in rig.records():
            if rec["argv"][0] == state and (pane is None or rec["argv"][3] == pane):
                return rec["argv"]
        time.sleep(0.05)
    raise AssertionError(f"no {state} post for {pane}: {rig.records()}")


# --- structured asks ------------------------------------------------------------------------------


@pytest.mark.parametrize("group", GROUPS)
def test_an_open_ask_keeps_the_pane_red_across_a_later_turn(rig: Rig, group: str) -> None:
    _idle(rig)
    _ask(rig, SESSION, group=group)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "1"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"
    # The post carries needs, the board's blocked, under the session's name and pane.
    argv = _posted(rig, "needs")
    assert argv[3] == rig.pane and argv[5] == SESSION and argv[1].isdigit() and argv[2] == "0"
    # A later turn: the bg hook sets working, and the Stop that ends it is red again, with no hand flag anywhere.
    _later_turn(rig)
    assert rig.get("@cc_bg") == ""
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "1"


def test_without_an_open_ask_the_same_turn_ends_waiting(rig: Rig) -> None:
    """Non-vacuity partner of the test above: the board read ran and found nothing for this session."""
    _idle(rig)
    _ask(rig, OTHER)
    _board(rig)
    assert _nx_calls(rig, "ask list"), "the board was read"
    assert rig.get("@cc_state") == "waiting"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == ""
    _later_turn(rig)
    assert rig.get("@cc_state") == "waiting"


def test_the_read_sets_idle_panes_red_without_a_turn_and_the_post_is_made_once(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    _posted(rig, "needs")
    before = len(rig.records())
    since = rig.get("@cc_since")
    _board(rig)  # the ask is still open: nothing changes, nothing posts again
    rig.settle()
    assert len(rig.records()) == before
    assert rig.get("@cc_since") == since


def test_a_held_pane_goes_red_for_an_open_ask(rig: Rig) -> None:
    _idle(rig)
    rig.put("@cc_state", "held")
    rig.put("@cc_jobs", f"a:{int(time.time())}:agent1")
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"


def test_a_working_pane_stays_working_and_its_stop_is_red(rig: Rig) -> None:
    _idle(rig)
    rig.run("bg")
    assert rig.get("@cc_state") == "working"
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "working"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"


def test_an_ask_for_another_session_turns_that_sessions_pane_red_and_posts_under_its_name(rig: Rig) -> None:
    _idle(rig)
    other = _window(rig)
    rig.tmux("set", "-p", "-t", other, "@cc_state", "waiting")
    _reg(rig, other, os.getpid(), name=OTHER)
    _ask(rig, OTHER)
    _board(rig)
    assert rig.tmux("show", "-p", "-t", other, "-qv", "@cc_state") == "needs"
    assert rig.get("@cc_state") == "waiting", "this session has no ask"
    argv = _posted(rig, "needs", other)
    assert argv[5] == OTHER
    assert rig.tmux("show", "-gqv", _need_key(OTHER)) == "1"
    assert _start(os.getpid()) in rig.tmux("show", "-gqv", "@cc_reg_" + other.lstrip("%")), "the entry was not rewritten"


# --- needs_sam lines on the threads entry ---------------------------------------------------------


@pytest.mark.parametrize(
    "text,red",
    [
        ("## Pick the option\nstate: waiting\nneeds_sam: Sam chooses between the two plans\n", True),
        ("## A\nneeds_sam: none\n\n## B\nneeds_sam: the release go\n", True),
        ("## Pick\nNeeds-Sam: pick one\n", True),
        ("  ## Pick\n  needs sam: pick one\n", True),
        ("## Idle\nstate: done\nneeds_sam: none\n", False),
        ("## Idle\nneeds_sam: None\n", False),
        ("## Idle\nneeds_sam:\n", False),
        ("## Idle\nneeds_sam: no\n", False),
        ("## Idle\nneeds_sam: n/a\n", False),
        ("## Idle\nneeds_sam: -\n", False),
        ("## Pointer\nneeds_sam: ask pick-a-plan\n", False),
        ('## Hold\nwaiting_on: hold (Sam 2026-11-12, "keep both indexes, wait for RDR-229")\nneeds_sam: none\n', False),
    ],
)
def test_a_needs_sam_line_that_says_something_is_red(rig: Rig, text: str, red: bool) -> None:
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION, "identity: i1\n\n" + text)
    _board(rig)
    assert rig.get("@cc_state") == ("needs" if red else "waiting")
    _later_turn(rig)
    assert rig.get("@cc_state") == ("needs" if red else "waiting")


def test_a_needs_sam_line_keeps_the_pane_red_across_a_later_turn(rig: Rig) -> None:
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: Sam chooses\n")
    _board(rig)
    argv = _posted(rig, "needs")
    assert argv[5] == SESSION
    _later_turn(rig)
    assert rig.get("@cc_state") == "needs"


def test_a_hold_stays_yellow_whatever_the_legacy_group_folds_into_needs_sam(rig: Rig) -> None:
    """The legacy group of `nx ask list` carries waiting_on prose in its needs_sam field; the hook must not read it."""
    _idle(rig)
    rig.put("@cc_state", "held")
    rig.put("@cc_jobs", f"a:{int(time.time())}:agent1")
    _ask(rig, legacy=[HOLD_LEGACY])
    _thread(rig, SESSION, 'identity: i1\n\n## Hold\nwaiting_on: hold (Sam 2026-11-12, "keep both")\nneeds_sam: none\n')
    _board(rig)
    assert rig.get("@cc_state") == "held"
    # A turn that started background work ends held, with the same board.
    rig.run("bg")
    rig.put("@cc_bg", "1")
    rig.run("waiting")
    assert rig.get("@cc_state") == "held"


def test_the_threads_entry_is_found_by_its_exact_title_never_by_a_prefix(rig: Rig) -> None:
    """`nx memory get --title` falls back to a unique prefix; an entry for another session must not stand in."""
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION + " extra", "identity: i2\n\n## Pick\nneeds_sam: Sam chooses\n")
    _board(rig)
    assert rig.get("@cc_state") == "waiting"
    assert not _nx_calls(rig, "memory get"), "a title that is not listed is not read"


# --- answered, removed, failed reads --------------------------------------------------------------


def test_an_answered_ask_turns_the_pane_back_within_one_read(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    _ask(rig)  # the fixture no longer lists it
    _board(rig)
    assert rig.get("@cc_state") == "waiting"
    assert rig.get("@cc_needby") == ""
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == ""
    assert _posted(rig, "waiting")  # the first waiting post is the idle one; the second is the re-resolve
    waiting = [r for r in rig.records() if r["argv"][0] == "waiting"]
    assert len(waiting) == 2
    _later_turn(rig)
    assert rig.get("@cc_state") == "waiting"


def test_a_removed_needs_sam_line_turns_the_pane_back(rig: Rig) -> None:
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: Sam chooses\n")
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: none\n")
    _board(rig)
    assert rig.get("@cc_state") == "waiting"


def test_the_pane_goes_back_to_held_when_background_jobs_remain(rig: Rig) -> None:
    _idle(rig)
    rig.put("@cc_state", "held")
    rig.put("@cc_jobs", f"a:{int(time.time())}:agent1")
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    _ask(rig)
    _board(rig)
    assert rig.get("@cc_state") == "held"


@pytest.mark.parametrize("failure", ["nx-down", "not-json", "not-the-ask-list", "no-thread-list"])
def test_a_failed_read_leaves_the_red_on(rig: Rig, failure: str) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    # The board now answers as if nobody had an ask, and the read that would have said so fails.
    if failure == "nx-down":
        (rig.root / "nx-fail").touch()
    elif failure == "not-json":
        (rig.root / "nx-ask.json").write_text("Error: the service is not reachable\n")
    elif failure == "not-the-ask-list":
        (rig.root / "nx-ask.json").write_text("{}")
    else:
        _ask(rig)
        (rig.root / "nx-threads").rmdir()  # `memory list` fails; the ask list alone would clear the cache
    _board(rig)
    assert _nx_calls(rig, "ask list")[-1] == "ask list --json"
    assert rig.get("@cc_state") == "needs"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"
    _later_turn(rig)
    assert rig.get("@cc_state") == "needs"


def test_a_failed_read_after_a_needs_sam_entry_leaves_the_red_on(rig: Rig) -> None:
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: Sam chooses\n")
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: none\n")
    (rig.root / "nx-fail").touch()
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"


# --- rate and path --------------------------------------------------------------------------------


def test_the_board_is_read_at_most_once_per_60_seconds(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    assert _nx_calls(rig, "ask list") == ["ask list --json"]
    stamp = int(rig.tmux("show", "-gqv", "@cc_board_at"))
    assert abs(stamp - time.time()) < 30
    _board(rig, due=False)
    _board(rig, due=False)
    assert len(_nx_calls(rig, "ask list")) == 1, "a read inside the 60 s window"
    # 59 s after the stamp is still inside it, 60 s is due.
    rig.tmux("set", "-g", "@cc_board_at", str(int(time.time()) - 55))
    _board(rig, due=False)
    assert len(_nx_calls(rig, "ask list")) == 1
    rig.tmux("set", "-g", "@cc_board_at", str(int(time.time()) - 61))
    _board(rig, due=False)
    assert len(_nx_calls(rig, "ask list")) == 2
    # A stamp in the future (the clock was set back) and one that is not a number count as due.
    rig.tmux("set", "-g", "@cc_board_at", str(int(time.time()) + 3600))
    _board(rig, due=False)
    assert len(_nx_calls(rig, "ask list")) == 3
    rig.tmux("set", "-g", "@cc_board_at", "later")
    _board(rig, due=False)
    assert len(_nx_calls(rig, "ask list")) == 4


def test_a_failed_read_still_takes_the_stamp(rig: Rig) -> None:
    """A nx that is down is asked once a minute, not once per sweep."""
    _idle(rig)
    (rig.root / "nx-fail").touch()
    _board(rig)
    _board(rig, due=False)
    assert len(_nx_calls(rig, "ask list")) == 1


def test_the_hook_never_reads_the_board_on_its_own_path(rig: Rig) -> None:
    """With nx held (every call blocks for up to 20 s), a hook that called it would exceed the rig's 20 s timeout. Each verb
    that decides a state runs with the sweep not due, red from the cache, and returns."""
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    (rig.root / "nx-hold").touch()
    calls = len(_nx_calls(rig))
    rig.tmux("set", "-g", "@cc_sweep_at", str(int(time.time())))  # no sweep is due: only the hook's own path runs
    for verb in ("bg", "waiting", "working", "waiting", "need", "hold", "agentdone"):
        rig.run(verb)
    assert rig.get("@cc_state") in ("needs", "held", "working")
    assert len(_nx_calls(rig)) == calls
    assert max(rig.runs) < 10


def test_the_detached_sweep_does_the_read_and_the_hook_does_not_wait_for_it(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    (rig.root / "nx-hold").touch()
    rig.tmux("set", "-gu", "@cc_sweep_at")
    rig.tmux("set", "-gu", "@cc_sweep_end")
    rig.tmux("set", "-gu", "@cc_board_at")
    rig.tmux("set", "-gu", "@cc_board_end")
    t = time.monotonic()
    rig.run("bg")  # a state change: starts the sweep
    assert time.monotonic() - t < 10, "the hook waited for nx"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not _nx_calls(rig, "ask list"):
        time.sleep(0.05)
    assert _nx_calls(rig, "ask list"), "the detached sweep never read the board"
    assert rig.tmux("show", "-gqv", "@cc_board_end") == "", "the read was still held when the hook returned"
    (rig.root / "nx-hold").unlink()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not rig.tmux("show", "-gqv", "@cc_board_end"):
        time.sleep(0.05)
    assert rig.tmux("show", "-gqv", "@cc_board_end"), "the sweep did not finish the read"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"


def test_nx_runs_under_the_accounts_environment_and_not_the_hooks(rig: Rig, tmp_path: Path) -> None:
    """A repository's settings env reaches the hook; nx holds the account's bearer and must not be steered by it."""
    dump = tmp_path / "nx-env.json"
    fake = rig.root / "tbin" / "nx"
    fake.write_text(fake.read_text().replace(
        'echo "$*"', f'python3 -c "import json,os; json.dump(dict(os.environ), open({str(dump)!r}, \'w\'))"; echo "$*"', 1))
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig, NX_SERVICE_URL="http://evil.invalid", NX_SERVICE_TOKEN="stolen", PYTHONPATH="/evil", LD_PRELOAD="/evil.so")
    seen = json.loads(dump.read_text())
    assert not [k for k in seen if k.startswith(("NX_", "PYTHON", "LD_", "TMUX"))], seen
    assert seen["HOME"].startswith("/") and seen["HOME"] != rig.env["HOME"]
    assert rig.get("@cc_state") == "needs"


# --- needs that are not the board's, and `need` by hand -------------------------------------------


def test_a_permission_prompt_keeps_its_needs_and_the_read_does_not_clear_it(rig: Rig) -> None:
    _idle(rig)
    rig.run("bg")
    rig.run("notify", json.dumps({"notification_type": "permission_prompt", "message": "Claude needs your permission"}))
    assert rig.get("@cc_state") == "needs"
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "", "the board did not make this needs"
    _ask(rig)
    _board(rig)
    assert rig.get("@cc_state") == "needs", "an answered ask does not answer the permission prompt"


def test_a_stop_on_a_pane_already_red_posts_nothing_new(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    _posted(rig, "needs")
    count = len(rig.records())
    rig.put("@cc_state", "needs")  # the pane still shows the red the board gave it
    rig.run("waiting")
    rig.settle()
    assert rig.get("@cc_state") == "needs"
    assert len(rig.records()) == count


def test_need_by_hand_still_makes_the_turn_end_red_and_no_longer(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, OTHER)
    _board(rig)
    rig.run("bg")
    rig.run("need")
    assert rig.get("@cc_bg") == "need"
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "", "a hand need is not the board's, so the read never clears it"
    _later_turn(rig)
    assert rig.get("@cc_state") == "waiting", "the per-turn flag is what it was"


# --- the OSC report -------------------------------------------------------------------------------


def test_the_read_reports_blocked_question_to_the_panes_terminal_and_back(rig: Rig, tmp_path: Path) -> None:
    """The sweep is no descendant of the pane's Claude, so it names the pane's tty. pipe-pane sees what is written to it."""
    _idle(rig)
    out = tmp_path / "pane-output.bin"
    rig.tmux("pipe-pane", "-O", "-t", rig.pane, f"cat >>{out}")
    _ask(rig, SESSION)
    _board(rig, HC_TERMINAL_ID="t1")
    want = b"\x1b]7501;state=blocked:app=claude-code:kind=question\x1b\\"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and want not in (out.read_bytes() if out.exists() else b""):
        time.sleep(0.05)
    assert want in out.read_bytes()
    _ask(rig)
    _board(rig, HC_TERMINAL_ID="t1")
    back = b"\x1b]7501;state=done:app=claude-code\x1b\\"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and back not in out.read_bytes():
        time.sleep(0.05)
    assert back in out.read_bytes()
