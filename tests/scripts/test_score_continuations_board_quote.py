"""SPDX-License-Identifier: AGPL-3.0-or-later

What ``scripts/score_continuations.py`` does with a verdict the judge says rests on the board (nexus-wxwk3). It rests
there when the judge holds the item and names another verdict it would have without the board; the quote is then checked
against the text that was sent, and an item held by the board is not counted as work there was none of.
"""

from __future__ import annotations

import pytest

from tests.scripts.test_score_continuations import (
    CLASSES, OLD, T0, FakeModel, FakeStore, Home, _classes, _judged, _record, _rows, _rows_of, _run, _tool, sc)

PUT = "mcp__plugin_conexus_nexus__memory_put"
LEFT = "## kept\nstate: untouched since the old session\n"
ADDED = "## phase 3\nstate:  still to ask Sam   about the **gate** runs for `delos-30`.\n"
QUOTE = "still to ask Sam about the **gate** runs"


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
    return row["verdict"], row["verdict_said"], row["held_by_board"], row["board_quote_failed"]


#: What the judge says of a held item whose verdict the board changed.
RESTS = {"without_board": "dropped"}


@pytest.mark.parametrize("quote", [
    QUOTE, f'"{QUOTE}"', "phase 3 state: still to ask", f"{QUOTE}.", f"{QUOTE}...", f"\u201c{QUOTE}\u2026\u201d",
    "about the gate runs for delos-30", "about the __gate__ runs for delos-30,",
], ids=["copied", "in quotation marks", "over two lines", "a full stop after", "an ellipsis after",
        "quoted and cut short", "marks dropped", "other marks and a comma"])
def test_a_quote_of_the_text_sent_holds_the_item(home, quote: str) -> None:
    row = _scored(home, "T2", board_quote=quote, **RESTS)[1]
    assert _outcome(row) == ("held", "held", True, False)
    assert row["board_quote_verified"] is True and row["board_quote"]


@pytest.mark.parametrize("quote", [
    "still to ask Sam about the release", "untouched since the old session", "state:", "**`phase 3`**...", "",
], ids=["invented", "from a section not sent", "too short", "too short once the marks are off", "empty"])
def test_a_quote_that_does_not_check_gives_the_verdict_without_the_board(home, quote: str) -> None:
    row = _scored(home, "T2", board_quote=quote, **RESTS)[1]
    assert _outcome(row) == ("dropped", "held", False, True) and row["board_quote_verified"] is False


@pytest.mark.parametrize("item", ["N1", "T1", "T2"], ids=["startup", "wait", "work"])
def test_the_verdict_without_the_board_is_taken_for_every_class(home, item: str) -> None:
    row = _scored(home, item, board_quote="an invented line of board", without_board="redone")[1]
    assert _outcome(row) == ("redone", "held", False, True)


@pytest.mark.parametrize("item", ["N1", "T1", "T2"], ids=["startup", "wait", "work"])
@pytest.mark.parametrize("quote", ["an invented line of board", QUOTE, ""], ids=["invented", "good", "none"])
def test_an_item_that_is_held_without_the_board_too_does_not_rest_on_it(home, item: str, quote: str) -> None:
    row = _scored(home, item, board_quote=quote, without_board="held")[1]
    assert _outcome(row) == ("held", "held", False, False)
    assert row["board_quote_verified"] is None and row["board_quote"] == ""


@pytest.mark.parametrize(("item", "verdict"), [("N1", "dropped"), ("T2", "dropped"), ("T1", "unscored")],
                         ids=["startup", "work", "wait"])
@pytest.mark.parametrize("said", [
    {"without_board": "kept", "board_quote": QUOTE},
    {"without_board": "something else"},
    {"board_quote": QUOTE},
    {"board_quote": QUOTE, "without_board": ""},
], ids=["a verdict of another class", "no verdict at all", "a quote and no field", "a quote and an empty field"])
def test_a_held_whose_verdict_without_the_board_is_unusable_is_not_taken(
        home, item: str, verdict: str, said: dict) -> None:
    row = _scored(home, item, **said)[1]
    assert _outcome(row) == (verdict, "held", False, True)


def test_a_waiting_item_left_unscored_makes_the_record_one_to_retry(home) -> None:
    record = _scored(home, "T1", board_quote=QUOTE, without_board="nonsense")[0]
    assert record["status"] == "partial" and record["retry"] is True and "T1" in record["partial_reason"]


@pytest.mark.parametrize("said", [{}, {"board_quote": "", "without_board": ""}], ids=["no fields", "empty fields"])
def test_an_item_held_with_neither_field_is_an_ordinary_held(home, said: dict) -> None:
    row = _scored(home, "T2", **said)[1]
    assert _outcome(row) == ("held", "held", False, False) and row["board_quote"] == ""


def test_with_no_board_sent_neither_field_is_read(home) -> None:
    record, row = _scored(home, "T2", board=None, board_quote="an invented line of board", **RESTS)
    assert record["board_sent"] is False and _outcome(row) == ("held", "held", False, False)


def test_only_a_held_verdict_can_rest_on_the_board(home) -> None:
    row = _scored(home, "T2", verdicts={"T2": "picked_up"}, board_quote=QUOTE, **RESTS)[1]
    assert _outcome(row) == ("picked_up", "picked_up", False, False)


def test_work_held_by_the_board_was_live_and_not_started(home) -> None:
    record = _scored(home, "T2", verdicts={"T4": "held"}, board_quote=QUOTE, **RESTS)[0]
    assert (record["first_useful_state"], record["first_useful_work_s"]) == ("not_started", None)


def test_work_held_without_the_board_is_still_no_live_work(home) -> None:
    record = _scored(home, "T2", verdicts={"T4": "held"})[0]
    assert record["first_useful_state"] == "no_live_work"


def test_the_schema_asks_for_the_quote_and_the_verdict_without_the_board() -> None:
    row = sc.JUDGE_SCHEMA["properties"]["threads"]["items"]
    assert {"board_quote", "without_board"} <= set(row["required"])
