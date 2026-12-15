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
import pwd
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.scripts.test_claude_tmux_state_post import SESSION, Rig, rig  # noqa: F401 -- `rig` is a fixture
from tests.scripts.test_claude_tmux_state_sweep import _dead_pid, _reg, _start, _window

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


def _ask(rig: Rig, *entries: str, group: str = "interrupt", legacy: list[dict] | None = None, extra: dict | None = None,
         blocking: bool | None = None) -> None:
    """The `nx ask list --json` answer: one structured ask per entry (session name) in `group`; every group is present.
    `blocking` sets the ask's blocking flag, which the real list carries on every ask; None leaves it out."""
    body = {g: [] for g in (*GROUPS, "answered")}
    body[group] = [{"ref": f"{e}/q", "id": "q", "entry": e, "identity": "i1", "question": "which?",
                    **({} if blocking is None else {"blocking": blocking})} for e in entries]
    body["legacy"] = legacy or []
    body.update(extra or {})
    (rig.root / "nx-ask.json").write_text(json.dumps(body), encoding="utf-8")
    (rig.root / "nx-threads").mkdir(exist_ok=True)
    # nx memory list with no entry at all answers "No entries found." and the read takes that for no answer: the session
    # has an entry (without a need in it) unless a test writes its own.
    if not (rig.root / "nx-threads" / SESSION).exists():
        _thread(rig, SESSION, "identity: i1\n")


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


def _board_only(rig: Rig, *, due: bool = True, **env_over: str) -> None:
    """One board read through `board-run`, the verb a Stop's detached read runs, without the registry sweep before it. With the
    stamp forgotten it does not wait for the 10 s floor."""
    if due:
        rig.tmux("set", "-gu", "@cc_board_at")
    subprocess.run([str(rig.hook), "board-run", rig.pane], env={**rig.env, **env_over}, stdin=subprocess.DEVNULL,
                   capture_output=True, timeout=60, check=True)


def _wait_for(what: str, ok, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ok():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _arm_kick(rig: Rig, stamp_age: int) -> None:
    """Let the next Stop start its own read: no kick pending, the last read `stamp_age` seconds old, no read finished yet."""
    rig.tmux("set", "-g", "@cc_board_at", str(int(time.time()) - stamp_age))
    rig.tmux("set", "-gu", "@cc_board_kick")
    rig.tmux("set", "-gu", "@cc_board_end")


def _wait_board_end(rig: Rig) -> None:
    _wait_for("the read to finish", lambda: bool(rig.tmux("show", "-gqv", "@cc_board_end")))


def _idle(rig: Rig) -> None:
    """A session in its pane that finished a turn: working (which registers and names it), then waiting. The sweep stamp is
    set first, so no detached sweep starts and reads the board behind the test's back; the tests that want one clear it."""
    now = str(int(time.time()))
    rig.tmux("set", "-g", "@cc_sweep_at", now)
    rig.tmux("set", "-g", "@cc_board_kick", now)  # a read a Stop started is pending: none starts behind the test's back
    rig.put("@cc_state", "waiting")
    rig.run("bg")
    rig.run("waiting")
    assert rig.get("@cc_state") == "waiting"


def _later_turn(rig: Rig, strong: bool = False) -> None:
    """A turn nobody typed (a cron tick, a peer's mail): a tool runs, then Stop. Under a strong need (a blocking ask or a
    needs_sam line) the tool call leaves the pane red instead of working (test_claude_tmux_state_needs_strong.py)."""
    rig.run("bg")
    assert rig.get("@cc_state") == ("needs" if strong else "working")
    rig.run("waiting")


def _spawns(rig: Rig, pane: str | None = None) -> int:
    """How many times the hook started the post helper for the pane: its @cc_post counter, which the hook raises before it
    spawns, so a post that did not happen shows as no change at once and nothing is waited for."""
    out = rig.get("@cc_post") if pane is None else rig.tmux("show", "-p", "-t", pane, "-qv", "@cc_post")
    return int(out or 0)


def _all_posts(rig: Rig) -> list[dict]:
    """Every helper record the hook has started for the rig's pane, waited for. The hook raises @cc_post before each detached
    spawn, so the count is known when the hook returns and only the records' landing is waited on (bounded by wait_records)."""
    return rig.wait_records(_spawns(rig))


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
    assert rig.get("@cc_needby") == "waiting"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"
    # The post carries needs, the board's blocked, under the session's name and pane.
    argv = _posted(rig, "needs")
    assert argv[3] == rig.pane and argv[5] == SESSION and argv[1].isdigit() and argv[2] == "0"
    # A later turn: the bg hook sets working, and the Stop that ends it is red again, with no hand flag anywhere.
    _later_turn(rig)
    assert rig.get("@cc_bg") == ""
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "waiting"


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
    before = _spawns(rig)
    since = rig.get("@cc_since")
    _board(rig)  # the ask is still open: nothing changes, nothing posts again
    assert _spawns(rig) == before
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
        ("## Dangling\nneeds_sam: ask pick-a-plan\n", True),
        ("## Prose\nneeds_sam: ask Sam which plan\n", True),
        ("## Spelled\nNeeds  -  Sam : pick\n", True),
        ("## Next line\nneeds_sam:\nSam picks the plan\nstate: x\n", True),
        ("## Next line after a blank\nneeds_sam:\n\n   Sam picks the plan\n", True),
        ("## Next line is a field\nneeds_sam:\nstate: waiting\n", False),
        ("## Next line is a heading\nneeds_sam:\n## Next\nstate: x\n", False),
        ("## Waiting on Sam\nwaiting_on: Sam's word on the plan\nneeds_sam: none\n", False),
        ('## Hold\nwaiting_on: hold (Sam 2026-11-12, "keep both indexes, wait for RDR-229")\nneeds_sam: none\n', False),
    ],
)
def test_a_needs_sam_line_that_says_something_is_red(rig: Rig, text: str, red: bool) -> None:
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION, "identity: i1\n\n" + text)
    _board(rig)
    assert rig.get("@cc_state") == ("needs" if red else "waiting")
    _later_turn(rig, strong=red)
    assert rig.get("@cc_state") == ("needs" if red else "waiting")


def test_a_needs_sam_line_keeps_the_pane_red_across_a_later_turn(rig: Rig) -> None:
    _idle(rig)
    _ask(rig)
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: Sam chooses\n")
    _board(rig)
    argv = _posted(rig, "needs")
    assert argv[5] == SESSION
    _later_turn(rig, strong=True)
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
    (rig.root / "nx-threads" / SESSION).unlink()  # this session has no entry; another one's title starts with its name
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
    # The first waiting post is the idle one; the second is the re-resolve. Each post is a detached helper that writes its record
    # when it gets the CPU, so wait for every spawn the pane's counter shows before counting: waiting for "a waiting record" is
    # met at once by the idle one and read the file before the re-resolve's record landed (develop CI, 78cc688510, where the
    # one waiting record was post 2). One post per change, numbered by the counter: a spawn the hook skipped shows as a gap.
    posts = _all_posts(rig)
    assert sorted(int(r["argv"][4]) for r in posts) == [1, 2, 3, 4], "working, waiting, needs, waiting"
    waiting = [r for r in posts if r["argv"][0] == "waiting"]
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
        shutil.rmtree(rig.root / "nx-threads")  # `memory list` fails; the ask list alone would clear the cache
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
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "2", "a needs_sam line is a strong need and the failed read left it"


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
    rig.tmux("set", "-g", "@cc_board_kick", str(int(time.time())))  # nor a Stop's read, however slow the box has made the test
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
    count = _spawns(rig)
    rig.put("@cc_state", "needs")  # the pane still shows the red the board gave it
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"
    assert _spawns(rig) == count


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


# --- the read is re-armed by a Stop ---------------------------------------------------------------


@pytest.mark.parametrize("age", [20, 8])
def test_a_short_turn_that_files_an_ask_is_red_at_its_stop_with_no_other_hook(rig: Rig, age: int) -> None:
    """The turn start's sweep took the 60 s stamp, so no sweep reads at the Stop: the Stop starts its own read, held to the
    10 s floor when the last read was younger (age 8 waits 2 s)."""
    _idle(rig)
    _ask(rig)
    rig.run("bg")
    _ask(rig, SESSION)  # the turn files the ask
    _arm_kick(rig, age)
    rig.run("waiting")
    assert rig.get("@cc_state") == "waiting", "the hook itself did not read the board"
    _wait_board_end(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "waiting"
    assert _posted(rig, "needs")[5] == SESSION


def test_an_answer_inside_the_window_is_seen_at_the_next_stop_with_no_other_hook(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    rig.run("bg")  # the turn that answers
    _ask(rig)
    _arm_kick(rig, 20)
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs", "the Stop paints from the cache it has"
    _wait_board_end(rig)
    assert rig.get("@cc_state") == "waiting"
    assert rig.get("@cc_needby") == ""


def test_a_stop_starts_one_read_while_one_is_pending(rig: Rig) -> None:
    """Two Stops inside one wait share a read: the second finds the first's @cc_board_kick."""
    _idle(rig)
    _ask(rig)
    _arm_kick(rig, 20)
    (rig.root / "nx-hold").touch()
    rig.run("bg")
    rig.run("waiting")
    _wait_for("the read to reach nx", lambda: bool(_nx_calls(rig, "ask list")))
    assert rig.tmux("show", "-gqv", "@cc_board_kick") == "", "the read cleared its own mark when it started"
    rig.run("bg")
    rig.run("waiting")  # a second read now: the first has started, so this Stop's ask would not be missed
    assert rig.tmux("show", "-gqv", "@cc_board_kick") != ""
    (rig.root / "nx-hold").unlink()
    _wait_for("both reads to be done", lambda: len(_nx_calls(rig, "ask list")) >= 2)


def test_the_stop_that_starts_a_read_does_not_wait_for_nx(rig: Rig) -> None:
    _idle(rig)
    _ask(rig)
    (rig.root / "nx-hold").touch()
    _arm_kick(rig, 20)
    rig.run("bg")
    rig.run("waiting")
    assert max(rig.runs) < 10
    _wait_for("the detached read to reach nx", lambda: bool(_nx_calls(rig, "ask list")))
    assert rig.tmux("show", "-gqv", "@cc_board_end") == ""
    (rig.root / "nx-hold").unlink()
    _wait_board_end(rig)


# --- a hold is given back -------------------------------------------------------------------------


def test_a_hold_with_no_jobs_is_held_again_when_the_ask_goes(rig: Rig) -> None:
    _idle(rig)
    rig.run("bg")
    rig.run("hold")
    rig.run("waiting")
    assert rig.get("@cc_state") == "held" and rig.get("@cc_jobs") == ""
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "held"
    _ask(rig)
    _board(rig)
    assert rig.get("@cc_state") == "held"
    assert rig.get("@cc_needby") == ""


def test_a_hold_that_ends_its_turn_red_is_given_back_too(rig: Rig) -> None:
    """The Stop is what resolved red here, not the read: the state it would have had is kept the same way."""
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    rig.run("bg")
    rig.run("hold")
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "held"
    _ask(rig)
    _board(rig)
    assert rig.get("@cc_state") == "held"


# --- asks that count ------------------------------------------------------------------------------


def test_a_malformed_ask_counts(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, extra={"malformed": [{"entry": SESSION, "thread": "t", "id": "q", "question": "?", "reason": "no options"}]})
    _board(rig)
    assert rig.get("@cc_state") == "needs"


def test_a_pointer_to_an_answered_or_an_open_ask_says_nothing_by_itself(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, extra={"answered": [{"entry": SESSION, "id": "pick-a-plan"}, {"entry": OTHER, "id": "elsewhere"}]})
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: ask pick-a-plan\n")
    _board(rig)
    assert rig.get("@cc_state") == "waiting"
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: ask elsewhere\n")  # an id that is another session's
    _board(rig)
    assert rig.get("@cc_state") == "needs"


def test_the_legacy_group_and_waiting_on_never_turn_a_pane_red(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, legacy=[{**HOLD_LEGACY, "needs_sam": "Sam picks the port"}])
    _thread(rig, SESSION, "identity: i1\n\n## T\nwaiting_on: Sam picks the port\nneeds_sam: none\n")
    _board(rig)
    assert rig.get("@cc_state") == "waiting"


# --- a partial read never clears red --------------------------------------------------------------


def test_a_session_whose_entry_nx_could_not_read_keeps_its_option(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    _ask(rig, extra={"unreadable": [SESSION]})  # its asks are not listed because its entry did not parse
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"
    _ask(rig, extra={"unreadable": []})  # readable again, and no ask
    _board(rig)
    assert rig.get("@cc_state") == "waiting"


def test_a_threads_listing_with_no_entries_is_no_answer(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    _board(rig)
    _ask(rig)
    (rig.root / "nx-threads" / SESSION).unlink()  # `nx memory list` now prints "No entries found."
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.tmux("show", "-gqv", _need_key(SESSION)) == "1"


def test_a_failed_read_writes_one_log_line_without_a_url_or_a_token(rig: Rig) -> None:
    _idle(rig)
    (rig.root / "nx-fail").touch()
    _board(rig)
    log = rig.root / "acct" / ".config" / "nexus" / "logs" / "session_state_post.log"
    lines = log.read_text().splitlines()
    assert len(lines) == 1 and " state=board: nx ask list failed" in lines[0], lines
    assert "http" not in lines[0].lower() and "token" not in lines[0].lower()


# --- who is painted, and when -----------------------------------------------------------------------


def test_a_pane_whose_claude_is_gone_is_neither_painted_nor_posted(rig: Rig) -> None:
    _idle(rig)
    other = _window(rig)
    rig.tmux("set", "-p", "-t", other, "@cc_state", "waiting")
    _reg(rig, other, _dead_pid(), name=OTHER)
    _ask(rig, OTHER)
    _board_only(rig)
    assert _nx_calls(rig, "ask list"), "the read ran"
    assert rig.tmux("show", "-p", "-t", other, "-qv", "@cc_state") == "waiting"
    assert _spawns(rig, other) == 0


def test_a_hook_that_sets_working_between_the_check_and_the_change_is_not_overwritten(rig: Rig, tmp_path: Path) -> None:
    """The read looked at the pane (waiting) and a bg hook sets working before the read changes it: the change is one
    conditional tmux command on the state it looked at, so it does nothing, and nothing is posted for it."""
    _idle(rig)
    _ask(rig, SESSION)
    hold, held = tmp_path / "hold", tmp_path / "held.log"
    hold.touch()
    proc = subprocess.Popen(
        [str(rig.hook), "board-run", rig.pane], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**rig.env, "FAKE_HOLD_STATE": rig.pane, "FAKE_HOLD_FILE": str(hold), "FAKE_HOLD_LOG": str(held)},
    )
    rig.tmux("set", "-gu", "@cc_board_at")
    try:
        _wait_for("the read to reach the pane", lambda: held.exists())
        posts = _spawns(rig)
        rig.run("bg")
        assert rig.get("@cc_state") == "working"
    finally:
        hold.unlink()
        proc.wait(timeout=60)
    assert rig.get("@cc_state") == "working"
    assert rig.get("@cc_needby") == ""
    assert _spawns(rig) == posts + 1, "only the bg hook's own post (working)"


# --- the read's own conditions ----------------------------------------------------------------------


def test_an_account_that_did_not_opt_in_has_no_board_read(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    (rig.root / "acct" / ".config" / "nexus" / "conexus.json").write_text('{"version": 1, "session_state_post": false}\n')
    _board(rig)
    assert _nx_calls(rig) == []
    assert rig.get("@cc_state") == "waiting"
    assert rig.tmux("show", "-gqv", "@cc_board_off") == "1"
    # A Stop then starts no read (the mark says so), and the account opting in again brings it back with the next sweep.
    (rig.root / "acct" / ".config" / "nexus" / "conexus.json").write_text('{"version": 1, "session_state_post": true}\n')
    _board(rig)
    assert rig.tmux("show", "-gqv", "@cc_board_off") == ""
    assert rig.get("@cc_state") == "needs"


def test_a_stop_for_an_account_that_did_not_opt_in_ends_in_a_read_that_does_nothing(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    (rig.root / "acct" / ".config" / "nexus" / "conexus.json").write_text('{"version": 1, "session_state_post": false}\n')
    _arm_kick(rig, 20)
    rig.run("bg")
    rig.run("waiting")
    _wait_board_end(rig)
    assert _nx_calls(rig) == []
    assert rig.tmux("show", "-gqv", "@cc_board_off") == "1"


def test_nx_runs_from_the_accounts_home_not_the_hooks_directory(rig: Rig) -> None:
    _idle(rig)
    _ask(rig, SESSION)
    elsewhere = rig.root / "a-repository"
    elsewhere.mkdir()
    subprocess.run([str(rig.hook), "sweep-run", rig.pane], env=rig.env, cwd=elsewhere, stdin=subprocess.DEVNULL,
                   capture_output=True, timeout=60, check=True)
    cwds = (rig.root / "nx.cwd").read_text().split("\n")[:-1]
    assert cwds and {os.path.realpath(c) for c in cwds} == {os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)}


def test_a_read_that_finds_another_in_flight_leaves_it_one_more_pass(rig: Rig) -> None:
    """The holder's calls are held; a second read that is due finds the lock, makes no call, and asks for another pass."""
    _idle(rig)
    _ask(rig, SESSION)
    (rig.root / "nx-hold").touch()
    first = subprocess.Popen([str(rig.hook), "board-run", rig.pane], env=rig.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rig.tmux("set", "-gu", "@cc_board_at")
    try:
        _wait_for("the first read to reach nx", lambda: bool(_nx_calls(rig, "ask list")))
        assert rig.tmux("show", "-gqv", "@cc_board_lock") != ""
        rig.tmux("set", "-g", "@cc_board_at", str(int(time.time()) - 100))
        calls = len(_nx_calls(rig))
        _board(rig, due=False)
        assert len(_nx_calls(rig)) == calls, "an overlapping read made a call"
        assert rig.tmux("show", "-gqv", "@cc_board_again") == "1"
    finally:
        (rig.root / "nx-hold").unlink()
        first.wait(timeout=60)
    assert len(_nx_calls(rig, "ask list")) == 2, "the holder read once more when it was done"
    assert rig.tmux("show", "-gqv", "@cc_board_lock") == "" and rig.tmux("show", "-gqv", "@cc_board_again") == ""
