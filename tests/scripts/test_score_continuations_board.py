"""SPDX-License-Identifier: AGPL-3.0-or-later

When ``scripts/score_continuations.py`` sends the judge the session's board entry, what it sends, and what it records
about it (nexus-wxwk3). Only an entry the new session wrote itself inside the window, with no later write by command,
is sent. The fixtures are those of ``test_score_continuations.py``.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from tests.scripts.test_score_continuations import (
    NEW, NONCE, OLD, T0, FakeModel, FakeStore, Home, _record, _result, _rows, _run, _tool, sc)

PUT = "mcp__plugin_conexus_nexus__memory_put"
#: The window of ``_rows()``: it opens at the restart prompt, ten seconds after T0.
START = T0 + 10


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


def _put(offset: float, tool_id: str, content: str, title: str = "marginalia", project: str = "threads") -> dict:
    return _tool(offset, tool_id, PUT, project=project, title=title, content=content)


def _cli(offset: float, tool_id: str, title: str = "marginalia", then: str = "") -> dict:
    """A board write by command: the content comes from a file, so the transcript does not have it."""
    return _tool(offset, tool_id, "Bash",
                 command=f"nx memory put - --project threads --title '{title}' < /tmp/b.md{then}")


def _subagent(home: Home, sid: str, *rows: dict) -> None:
    directory = home.projects / "-repo" / sid / "subagents"
    directory.mkdir(parents=True)
    (directory / "agent-x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _score(home: Home, *rows: dict, old: list[dict] | None = None,
           model: FakeModel | None = None) -> tuple[dict, str]:
    """Score one restart whose session did *rows*; returns its record and the judging prompt."""
    home.restart(rows=[_rows()[0], *rows])
    if old is not None:
        home.transcript(OLD, old)
    store, model = FakeStore(), model or FakeModel()
    _run(home, store, model, now=T0 + 90_000)
    return _record(store), model.prompts[-1]


def _sent(prompt: str) -> str:
    """The board section of a judging prompt."""
    return prompt.split("\n<board>\n", 1)[1].split("\n</board>\n", 1)[0]


def _recorded(record: dict) -> tuple:
    return (record["board_source"], record["board_stale"], record["board_sent"], record["board_sha256"],
            record["board_chars"])


def _as_sent(source: str, text: str) -> tuple:
    return source, False, True, hashlib.sha256(text.encode()).hexdigest(), len(text)


def _as_kept_back(source: str, stale: bool = False) -> tuple:
    return source, stale, False, None, None


# --- the one copy that is sent ---------------------------------------------------------------------------------------


def test_the_last_write_the_session_made_in_the_window_is_sent(home) -> None:
    record, prompt = _score(home, _put(60, "a", "first write"), _put(90, "b", "second write"),
                            old=[_put(-600, "c", "the old session's")])
    assert _sent(prompt) == "second write"
    assert _recorded(record) == _as_sent("window_write", "second write")


def test_the_record_holds_the_hash_and_length_of_the_board_and_not_its_text(home) -> None:
    record = _score(home, _put(60, "a", "BOARD-MARKER"))[0]
    assert record["board_sent"] is True and "BOARD-MARKER" not in json.dumps(record)


def test_a_subagents_write_in_the_window_is_the_sessions(home) -> None:
    _subagent(home, NEW, _put(90, "s", "the subagent's later write"))
    record, prompt = _score(home, _put(60, "a", "the session's"))
    assert _sent(prompt) == "the subagent's later write" and record["board_sent"] is True


@pytest.mark.parametrize("rows", [
    [_cli(30, "b"), _put(60, "a", "copy")],
    [_put(60, "a", "copy"), _cli(90, "b", title="halcyon")],
    [_put(60, "a", "copy"), _cli(90, "b"), _result(91, "b", "exit 1", error=True)],
    [_put(60, "a", "copy"), _cli(90, "b"), _result(91, "b", "Error: the write removes the identity line")],
    [_put(60, "a", "copy"), _cli(3700, "b")],
], ids=["command before it", "command to another entry", "failed command", "refused command", "command after the hour"])
def test_a_copy_nothing_wrote_over_is_sent(home, rows: list) -> None:
    record, prompt = _score(home, *rows)
    assert _sent(prompt) == "copy" and _recorded(record) == _as_sent("window_write", "copy")


# --- every other copy is kept back -----------------------------------------------------------------------------------

_KEPT_BACK = {
    "old session's copy": ([], [_put(-600, "c", "OLD-BOARD")], "old_session_write", False),
    "old copy, then a command by the old session": (
        [], [_put(-900, "a", "OLD-BOARD"), _cli(-600, "b")], "old_session_write", True),
    "old copy, then a command by the new session": (
        [_cli(60, "b")], [_put(-600, "a", "OLD-BOARD")], "old_session_write", True),
    "window copy written over by command": ([_put(60, "a", "NEW-BOARD"), _cli(90, "b")], None, "window_write", True),
    "written over in a command that then failed": (
        [_put(60, "a", "NEW-BOARD"), _cli(90, "b", then=" && grep -c x /tmp/b.md"), _result(91, "b", "1", error=True)],
        None, "window_write", True),
    "written by command only": ([_cli(60, "b")], None, "none", False),
    "no write at all": ([], None, "none", False),
    "written after the hour": ([_put(3700, "a", "NEW-BOARD")], None, "none", False),
    "written before the hour": ([_put(-600, "a", "NEW-BOARD")], None, "none", False),
}


@pytest.mark.parametrize(("rows", "old", "source", "stale"), _KEPT_BACK.values(), ids=_KEPT_BACK.keys())
def test_no_other_copy_is_sent(home, rows: list, old: list | None, source: str, stale: bool) -> None:
    record, prompt = _score(home, *rows, old=old)
    assert _recorded(record) == _as_kept_back(source, stale)
    assert sc.NO_BOARD in prompt and "BOARD" not in prompt and "<board>" not in prompt
    assert "OLD-BOARD" not in prompt and "NEW-BOARD" not in prompt


@pytest.mark.parametrize("refusal", [
    _result(91, "b", "hook refused", error=True),
    _result(91, "b", "Error: the write removes the identity line"),
], ids=["flagged by the harness", "said by the tool"])
def test_a_refused_write_is_not_the_board(home, refusal: dict) -> None:
    prompt = _score(home, _put(60, "a", "landed"), _result(61, "a", "Stored: [1] threads/marginalia"),
                                _put(90, "b", "refused"), refusal)[1]
    assert _sent(prompt) == "landed"


@pytest.mark.parametrize("other", [{"title": "marginalia-2"}, {"title": "halcyon"}, {"project": "nexus"}])
def test_a_write_to_another_entry_is_not_the_board(home, other: dict) -> None:
    record = _score(home, _put(60, "a", "another entry", **other))[0]
    assert _recorded(record) == _as_kept_back("none")


def test_a_window_cut_by_the_next_restart_bounds_the_board_too(home) -> None:
    home.restart(nonce="b" * 32, sid="33333333-next", old=NEW, written_at=START + 65, rows=[])
    record = _score(home, _put(200, "a", "after the next restart"))[0]
    assert _recorded(record) == _as_kept_back("none")


def test_the_old_sessions_subagent_writes_are_found(home) -> None:
    _subagent(home, OLD, _put(-600, "s", "the old subagent's"))
    record = _score(home, old=[])[0]
    assert _recorded(record) == _as_kept_back("old_session_write")


def test_a_receipt_with_no_seat_has_no_board(home) -> None:
    home.restart(seat="", rows=[_rows()[0], _put(60, "a", "written")])
    store, model = FakeStore(), FakeModel()
    _run(home, store, model)
    record = json.loads(store.records[f"i5-{NONCE}"])
    assert _recorded(record) == _as_kept_back("none") and sc.NO_BOARD in model.prompts[-1]


# --- what the judge is told ------------------------------------------------------------------------------------------


def test_with_a_board_the_judge_is_told_what_it_shows_and_to_quote_it(home) -> None:
    prompt = _score(home, _put(60, "a", "copy"))[1]
    said = " ".join(prompt.split())
    assert "the new session itself wrote" in said
    assert "the session wrote it there, so it is held, not dropped" in said
    assert "evidence line of an item held because of BOARD quotes" in said
    assert sc.NO_BOARD not in prompt


def test_the_board_goes_to_the_judge_only(home) -> None:
    model = FakeModel()
    _score(home, _put(60, "a", "BOARD-MARKER"), model=model)
    assert "BOARD-MARKER" not in model.prompts[0] and "BOARD-MARKER" in model.prompts[1]


def test_a_secret_on_the_board_never_reaches_the_judge(home) -> None:
    secret = "Zq9SecretZq9"
    prompt = _score(home, _put(60, "a", f"## work\nstate: password: {secret}\nref: ghp_{secret}{secret}\n"))[1]
    assert secret not in prompt and "[redacted]" in _sent(prompt)


def test_a_key_marker_named_in_one_thread_does_not_eat_the_next(home) -> None:
    content = "## redaction\nstate: -----BEGIN PRIVATE KEY----- is the marker\n## phase 3\nstate: still to ask\n"
    prompt = _score(home, _put(60, "a", content))[1]
    assert "## phase 3\nstate: still to ask" in _sent(prompt)


def test_a_long_board_is_cut_and_says_so(home) -> None:
    record, prompt = _score(home, _put(60, "a", "x" * (sc.BOARD_CAP + 500)))
    board = _sent(prompt)
    assert len(board) <= sc.BOARD_CAP and board.endswith(sc.BOARD_CUT)
    assert _recorded(record) == _as_sent("window_write", board)


def test_a_board_as_long_as_the_largest_live_one_is_whole(home) -> None:
    content = "y" * 24_000
    prompt = _score(home, _put(60, "a", content))[1]
    assert _sent(prompt) == content


# --- what is recorded when the judge is not reached ------------------------------------------------------------------


def test_a_record_that_never_reached_the_judge_sent_no_board(home) -> None:
    record = _score(home, _put(60, "a", "written"), model=FakeModel(classify_error="rate limited"))[0]
    assert _recorded(record) == _as_kept_back("none")


def test_a_board_sent_to_a_judge_that_failed_is_recorded_as_sent(home) -> None:
    record = _score(home, _put(60, "a", "written"), model=FakeModel(error="timed out"))[0]
    assert record["status"] == "partial" and _recorded(record) == _as_sent("window_write", "written")


def test_a_record_of_version_5_is_due_again_under_rescore(home) -> None:
    assert sc.SCORER_VERSION == "6"
    home.restart(rows=_rows())
    store = FakeStore()
    store.records[f"marginalia-{NONCE}"] = json.dumps({"status": "scored", "scorer_version": "5", "threads": []})
    assert _run(home, store, FakeModel()) == [], "not without --rescore"
    _run(home, store, FakeModel(), rescore=True)
    assert _record(store)["scorer_version"] == "6"
