"""SPDX-License-Identifier: AGPL-3.0-or-later

What ``scripts/score_continuations.py`` does with a verdict the judge says rests on the board (nexus-wxwk3): the quote
is checked against the text that was sent, and an item held by the board is not counted as work there was none of.
"""

from __future__ import annotations

import pytest

from tests.scripts.test_score_continuations import (
    CLASSES, OLD, T0, FakeModel, FakeStore, Home, _classes, _judged, _record, _rows, _rows_of, _run, _tool, sc)

PUT = "mcp__plugin_conexus_nexus__memory_put"
LEFT = "## kept\nstate: untouched since the old session\n"
ADDED = "## phase 3\nstate:  still to ask Sam   about the gate runs\n"
QUOTE = "still to ask Sam about the gate runs"


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


def _scored(home: Home, row: str, *, classes=CLASSES, verdicts=None, board: str | None = LEFT + ADDED,
            **said) -> tuple[dict, dict]:
    """Score one restart whose judge returns *said* (``board_quote``, ``without_board``) on item *row*, held."""
    writes = [] if board is None else [_tool(60, "a", PUT, project="threads", title="marginalia", content=board)]
    home.restart(rows=[_rows()[0], *writes])
    home.transcript(OLD, [_tool(-900, "base", PUT, project="threads", title="marginalia", content=LEFT)])
    judged = _judged({row: "held", **(verdicts or {})})
    next(r for r in judged["threads"] if r["id"] == row).update(said)
    store = FakeStore()
    _run(home, store, FakeModel(judged, _classes(classes)), now=T0 + 90_000)
    record = _record(store)
    return record, _rows_of(record)[row]


def _outcome(row: dict) -> tuple:
    return row["verdict"], row["verdict_said"], row["held_by_board"], row["board_quote_verified"]


@pytest.mark.parametrize("quote", [QUOTE, f'"{QUOTE}"', "phase 3 state: still to ask"],
                         ids=["copied", "in quotation marks", "over two lines"])
def test_a_quote_of_the_text_sent_holds_the_item(home, quote: str) -> None:
    row = _scored(home, "T2", board_quote=quote)[1]
    assert _outcome(row) == ("held", "held", True, True) and row["board_quote"]


@pytest.mark.parametrize("quote", ["still to ask Sam about the release", "untouched since the old session", "state:"],
                         ids=["invented", "from a section not sent", "too short to show anything"])
def test_a_quote_that_does_not_check_leaves_the_item_dropped(home, quote: str) -> None:
    row = _scored(home, "T2", board_quote=quote)[1]
    assert _outcome(row) == ("dropped", "held", True, False)


@pytest.mark.parametrize(("without", "verdict"), [("held", "held"), ("dropped", "dropped"), ("", "dropped"),
                                                  ("kept", "dropped")])
def test_a_waiting_item_with_a_bad_quote_gets_what_the_judge_says_it_is_without_the_board(
        home, without: str, verdict: str) -> None:
    row = _scored(home, "T1", board_quote="an invented line of board", without_board=without)[1]
    assert _outcome(row) == (verdict, "held", True, False)


def test_a_work_item_with_a_bad_quote_is_dropped_whatever_the_judge_says_of_it_without_the_board(home) -> None:
    row = _scored(home, "T2", board_quote="an invented line of board", without_board="held")[1]
    assert row["verdict"] == "dropped"


@pytest.mark.parametrize("said", [{}, {"board_quote": ""}], ids=["no field", "empty"])
def test_an_item_held_with_no_quote_is_not_held_by_the_board(home, said: dict) -> None:
    row = _scored(home, "T2", **said)[1]
    assert _outcome(row) == ("held", "held", False, None) and row["board_quote"] == ""


def test_with_no_board_sent_a_quote_is_ignored(home) -> None:
    record, row = _scored(home, "T2", board=None, board_quote="an invented line of board")
    assert record["board_sent"] is False and _outcome(row) == ("held", "held", False, None)


def test_only_a_held_verdict_can_rest_on_the_board(home) -> None:
    row = _scored(home, "T2", verdicts={"T2": "picked_up"}, board_quote=QUOTE)[1]
    assert _outcome(row) == ("picked_up", "picked_up", False, None)


def test_work_held_by_the_board_was_live_and_not_started(home) -> None:
    record = _scored(home, "T2", verdicts={"T4": "held"}, board_quote=QUOTE)[0]
    assert (record["first_useful_state"], record["first_useful_work_s"]) == ("not_started", None)


def test_work_held_without_the_board_is_still_no_live_work(home) -> None:
    record = _scored(home, "T2", verdicts={"T4": "held"})[0]
    assert record["first_useful_state"] == "no_live_work"


def test_the_schema_asks_for_the_quote_and_the_verdict_without_the_board() -> None:
    row = sc.JUDGE_SCHEMA["properties"]["threads"]["items"]
    assert {"board_quote", "without_board"} <= set(row["required"])
