# SPDX-License-Identifier: AGPL-3.0-or-later
"""A blocking ask or a needs_sam line turns a pane red even while it works (nexus-9hs8z; Sam 2026-12-13, "Red wins for blocking").

Session tamsin had a ``blocking: yes`` ask open about 18 h with its option set, but a background job kept its turns going, so
its pane stayed ``working`` and a Stop never showed red. The rule: a STRONG need (an open, answerable ask with
``blocking: yes``, or a needs_sam line that says something) shows needs on a working pane too; a WEAK need (every open ask
non-blocking, conditional or malformed) keeps the old behaviour (the Stop is red, an idle pane goes red, a working pane shows
working). The board read stores the strength in the option, ``@cc_need_<hex>`` (2 strong, 1 weak), and on each live pane of the
session as ``@cc_needlvl``, which the bg and working hooks read in the one tmux display they already make. Same rig as
test_claude_tmux_state_needs.py.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.scripts.test_claude_tmux_state_needs import (  # noqa: F401 -- `rig` is a fixture
    OTHER,
    SESSION,
    _ask,
    _board,
    _idle,
    _need_key,
    _nx_calls,
    _posted,
    _spawns,
    _thread,
    _wait_board_end,
    _wait_for,
    _arm_kick,
    rig,
)
from tests.scripts.test_claude_tmux_state_post import Rig

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")


def _working(rig: Rig) -> None:
    """The session mid-turn: idle, then a tool ran (the bg hook sets working)."""
    _idle(rig)
    rig.run("bg")
    assert rig.get("@cc_state") == "working"


def _no_kick(rig: Rig) -> None:
    """A read a Stop or a tool call started is pending now: none starts behind the test's back, however slow the box is."""
    rig.tmux("set", "-g", "@cc_board_kick", str(int(time.time())))


def _key(rig: Rig) -> str:
    return rig.tmux("show", "-gqv", _need_key(SESSION))


def test_a_blocking_ask_turns_a_working_pane_red_and_the_next_tool_call_keeps_it_red(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert _key(rig) == "2"
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"
    argv = _posted(rig, "needs")
    assert argv[3] == rig.pane and argv[5] == SESSION
    posts = _spawns(rig)
    since = rig.get("@cc_since")
    # The next tool call and the next prompt do not paint it green, and post nothing new.
    rig.run("bg")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"
    rig.run("working")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"
    assert _spawns(rig) == posts
    assert rig.get("@cc_since") == since
    # The Stop that ends the turn is red as before; the mark now names the state the Stop would have given.
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "waiting"


def test_a_prompt_or_tool_call_with_a_strong_need_is_red_before_any_board_read(rig: Rig) -> None:
    """The option is already 2 (an earlier read), the pane is idle: the next turn starts red, not working."""
    _idle(rig)
    rig.tmux("set", "-g", _need_key(SESSION), "2")
    rig.put("@cc_needlvl", "2")
    rig.run("working")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"
    _posted(rig, "needs")
    # Same for a turn that starts with a tool call (a peer message fires no UserPromptSubmit).
    rig.put("@cc_state", "waiting")
    rig.unset("@cc_needby")
    rig.run("bg")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"


def test_a_non_blocking_ask_leaves_a_working_pane_working_and_its_stop_is_red(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=False)
    _board(rig)
    assert _key(rig) == "1"
    assert rig.get("@cc_state") == "working"
    rig.run("bg")
    assert rig.get("@cc_state") == "working"
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "waiting"


def test_an_ask_with_no_blocking_field_is_weak(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION)
    _board(rig)
    assert _key(rig) == "1"
    assert rig.get("@cc_state") == "working"


def test_a_blocking_ask_in_the_conditional_group_is_weak(rig: Rig) -> None:
    """An `after:` ask is left out of the board's open count and only its asker clears it: it counts for a need, never a strong one."""
    _working(rig)
    _ask(rig, SESSION, group="conditional", blocking=True)
    _board(rig)
    assert _key(rig) == "1"
    assert rig.get("@cc_state") == "working"


def test_strong_wins_when_one_session_has_a_weak_and_a_blocking_ask(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, group="batch", blocking=False)
    data = json.loads((rig.root / "nx-ask.json").read_text())
    data["interrupt"] = [{"ref": f"{SESSION}/b", "id": "b", "entry": SESSION, "identity": "i1", "question": "x", "blocking": True}]
    (rig.root / "nx-ask.json").write_text(json.dumps(data), encoding="utf-8")
    _board(rig)
    assert _key(rig) == "2"
    assert rig.get("@cc_state") == "needs"


def test_a_strong_need_that_clears_gives_the_pane_back_its_working_state(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    _ask(rig, OTHER, blocking=True)  # the ask is answered or removed: nothing open for this session
    _board(rig)
    assert _key(rig) == ""
    assert rig.get("@cc_state") == "working"
    assert rig.get("@cc_needby") == ""
    _posted(rig, "working")
    # And a Stop now ends waiting, as without any need.
    rig.run("waiting")
    assert rig.get("@cc_state") == "waiting"


def test_a_strong_need_that_drops_to_weak_returns_a_working_marked_pane_to_working(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs" and rig.get("@cc_needby") == "working"
    _ask(rig, SESSION, blocking=False)  # still open, no longer blocking: weak leaves a working pane alone
    _board(rig)
    assert _key(rig) == "1"
    assert rig.get("@cc_state") == "working"
    assert rig.get("@cc_needby") == ""
    # The next tool call stays working, and the Stop is red (the weak rule).
    rig.run("bg")
    assert rig.get("@cc_state") == "working"
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"


def test_a_strong_to_weak_drop_leaves_a_pane_red_that_a_stop_made_red(rig: Rig) -> None:
    """The mark names `waiting` once a Stop has resolved red: the weak need keeps that pane red until the ask is gone."""
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs" and rig.get("@cc_needby") == "waiting"
    _ask(rig, SESSION, blocking=False)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "waiting"


@pytest.mark.parametrize(
    "text,strong",
    [
        ("## Pick the option\nstate: waiting\nneeds_sam: Sam chooses between the two plans\n", True),
        ("## Pick\nNeeds-Sam: pick one\n", True),
        ("## Idle\nneeds_sam: none\n", False),
    ],
)
def test_a_needs_sam_line_that_says_something_is_strong(rig: Rig, text: str, strong: bool) -> None:
    _working(rig)
    _ask(rig, OTHER)
    _thread(rig, SESSION, "identity: i1\n\n" + text)
    _board(rig)
    if strong:
        assert _key(rig) == "2"
        assert rig.get("@cc_state") == "needs"
        assert rig.get("@cc_needby") == "working"
    else:
        assert _key(rig) == ""
        assert rig.get("@cc_state") == "working"


def test_a_pane_that_a_permission_prompt_made_red_is_not_marked_by_the_read(rig: Rig) -> None:
    """Needs the board did not make carry no mark and the read leaves them: the strong rule only adds working panes."""
    _working(rig)
    rig.put("@cc_state", "needs")
    rig.unset("@cc_needby")
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == ""
    _ask(rig, OTHER)
    _board(rig)
    assert rig.get("@cc_state") == "needs", "no mark: the read does not clear it"


# --- the rest of the strong rule ------------------------------------------------------------------


def test_a_blocking_ask_in_the_answered_group_is_not_strong(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, group="answered", blocking=True)
    _board(rig)
    assert _key(rig) == ""
    assert rig.get("@cc_state") == "working"


def test_a_malformed_ask_is_weak_whatever_it_says(rig: Rig) -> None:
    _working(rig)
    _ask(rig, extra={"malformed": [{"entry": SESSION, "thread": "t", "id": "q", "question": "?", "reason": "no options",
                                    "blocking": True}]})
    _board(rig)
    assert _key(rig) == "1"
    assert rig.get("@cc_state") == "working"


def test_a_needs_sam_line_and_a_weak_ask_make_a_strong_need(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=False)
    _thread(rig, SESSION, "identity: i1\n\n## Pick\nneeds_sam: Sam picks the port\n")
    _board(rig)
    assert _key(rig) == "2"
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"


def test_a_session_whose_entry_nx_could_not_read_keeps_its_strength(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert _key(rig) == "2"
    _ask(rig, extra={"unreadable": [SESSION]})
    _board(rig)
    assert _key(rig) == "2"
    assert rig.get("@cc_needlvl") == "2"
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"


# --- the level on the pane, and what the hot path costs ---------------------------------------------


def test_the_read_keeps_the_level_on_the_pane_and_drops_it_with_the_need(rig: Rig) -> None:
    _working(rig)
    assert rig.get("@cc_needlvl") == ""
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_needlvl") == "2"
    _ask(rig, SESSION, blocking=False)
    _board(rig)
    assert rig.get("@cc_needlvl") == "1"
    _ask(rig, OTHER)
    _board(rig)
    assert rig.get("@cc_needlvl") == ""
    assert _key(rig) == ""


@pytest.mark.parametrize("blocking", [True, False])
def test_a_tool_call_makes_one_tmux_call_and_no_global_read(rig: Rig, tmp_path: Path, blocking: bool) -> None:
    """bg on a working pane (strong: red marked working; weak: working) reads the pane's own @cc_needlvl in the display it makes
    for @cc_state: one tmux call, no `show -g`, no board read."""
    _working(rig)
    _ask(rig, SESSION, blocking=blocking)
    _board(rig)
    log = tmp_path / "tmux.log"
    before = len(_nx_calls(rig))
    _no_kick(rig)
    rig.run("bg", FAKE_TMUX_LOG=str(log))
    calls = log.read_text().splitlines()
    assert len(calls) == 1 and calls[0].startswith("display "), calls
    rig.settle()
    assert len(_nx_calls(rig)) == before, "inside the 30 s window the tool call starts no read"


# --- hold and need by hand, bg and working on other states, under a strong need -----------------------


def test_hold_run_mid_turn_on_a_pane_the_strong_rule_made_red_flags_the_turn(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    posts = _spawns(rig)
    rig.run("hold")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"
    assert rig.get("@cc_bg") == "1"
    assert _spawns(rig) == posts, "no post for a flag"
    _no_kick(rig)
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "held"
    _ask(rig, OTHER)
    _board(rig)
    assert rig.get("@cc_state") == "held"


def test_need_run_mid_turn_on_a_pane_the_strong_rule_made_red_flags_the_turn(rig: Rig) -> None:
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    rig.run("need")
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working", "the mark is not dropped"
    assert rig.get("@cc_bg") == "need"
    _no_kick(rig)
    rig.run("waiting")
    assert rig.get("@cc_state") == "needs"


@pytest.mark.parametrize("verb", ["bg", "working"])
def test_a_held_pane_under_a_strong_need_goes_back_to_working_when_the_need_clears(rig: Rig, verb: str) -> None:
    _idle(rig)
    rig.put("@cc_state", "held")
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "held"
    rig.run(verb)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working", "the agent is working now: the mark says so"
    _ask(rig, OTHER)
    _board(rig)
    assert rig.get("@cc_state") == "working"
    assert rig.get("@cc_needby") == ""


def test_a_permission_prompt_pane_that_a_tool_call_marked_working_returns_to_working_when_the_need_clears(rig: Rig) -> None:
    _working(rig)
    rig.put("@cc_state", "needs")  # a permission prompt: no mark
    rig.unset("@cc_needby")
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs" and rig.get("@cc_needby") == ""
    rig.run("bg")  # the prompt was answered and the tool ran
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "working"
    _ask(rig, OTHER)
    _board(rig)
    assert rig.get("@cc_state") == "working"
    assert rig.get("@cc_needby") == ""


def test_an_answered_strong_need_clears_a_working_pane_through_the_tool_calls_own_read(rig: Rig) -> None:
    """A pane the agent keeps working never reaches a Stop: its tool calls re-arm the read."""
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs" and rig.get("@cc_needby") == "working"
    _ask(rig, OTHER)  # answered
    _arm_kick(rig, 40)  # the last read is older than the tool call's 30 s
    rig.run("bg")
    assert rig.get("@cc_state") == "needs", "the hook itself did not read the board"
    _wait_board_end(rig)
    assert rig.get("@cc_state") == "working"
    assert rig.get("@cc_needby") == ""
    assert rig.get("@cc_needlvl") == ""


def test_a_working_pane_held_red_starts_no_read_while_the_last_one_is_under_30_s_old(rig: Rig, tmp_path: Path) -> None:
    """board-run clears the pending-kick stamp as its read starts, so the kick window alone would let every tool call after
    it start another read (one every BOARD_FLOOR seconds for as long as the ask is open). The tool call checks the last
    read's start too: with no kick pending and a read 5 s old it makes its one tmux call and starts nothing."""
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs" and rig.get("@cc_needby") == "working"
    _arm_kick(rig, 5)
    log = tmp_path / "tmux.log"
    before = len(_nx_calls(rig))
    rig.run("bg", FAKE_TMUX_LOG=str(log))
    calls = log.read_text().splitlines()
    assert len(calls) == 1 and calls[0].startswith("display "), calls
    assert rig.tmux("show", "-gqv", "@cc_board_kick") == "", "no kick was taken"
    rig.settle()
    assert len(_nx_calls(rig)) == before, "no read started"


def test_a_stop_between_the_read_and_the_give_back_is_not_painted_over(rig: Rig, tmp_path: Path) -> None:
    """The read saw a pane the strong rule made red (mark working) and a need that fell to weak; a Stop lands before the
    change and re-marks the pane waiting. The conditional change checks the mark too, so the Stop's red stands."""
    _working(rig)
    _ask(rig, SESSION, blocking=True)
    _board(rig)
    assert rig.get("@cc_state") == "needs" and rig.get("@cc_needby") == "working"
    _ask(rig, SESSION, blocking=False)
    hold, held = tmp_path / "hold", tmp_path / "held.log"
    hold.touch()
    proc = subprocess.Popen(
        [str(rig.hook), "board-run", rig.pane], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**rig.env, "FAKE_HOLD_STATE": rig.pane, "FAKE_HOLD_FILE": str(hold), "FAKE_HOLD_LOG": str(held)},
    )
    rig.tmux("set", "-gu", "@cc_board_at")
    try:
        _wait_for("the read to reach the pane", lambda: held.exists())
        _no_kick(rig)
        rig.run("waiting")
        assert rig.get("@cc_state") == "needs"
        assert rig.get("@cc_needby") == "waiting"
    finally:
        hold.unlink()
        proc.wait(timeout=60)
    assert rig.get("@cc_state") == "needs"
    assert rig.get("@cc_needby") == "waiting"
