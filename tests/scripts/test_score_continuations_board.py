"""SPDX-License-Identifier: AGPL-3.0-or-later

When ``scripts/score_continuations.py`` sends the judge the session's board entry, what it sends, and what it records
about it (nexus-wxwk3). Only an entry the new session wrote itself inside the window, with no later write by command,
is sent, and of it only the sections that differ from the board the old session left. The fixtures are those of
``test_score_continuations.py``. What becomes of the judge's quote is in ``test_score_continuations_board_quote.py``.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from nexus.console.threads import _IGNORED_KEYS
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


#: What the old session left on its board; a window copy is compared with it section by section.
BASE = "## base\nstate: as the old session left it\n"


def _left(content: str = BASE, offset: float = -900) -> dict:
    return _put(offset, "base", content)


def _score(home: Home, *rows: dict, old: list[dict] | None = None,
           model: FakeModel | None = None) -> tuple[dict, str]:
    """Score one restart whose session did *rows*, after an old session that left :data:`BASE`; returns its record and
    the judging prompt."""
    home.restart(rows=[_rows()[0], *rows])
    home.transcript(OLD, [_left()] if old is None else old)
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
    assert record["board_sent"] is True and record["board_cut"] is False
    assert "BOARD-MARKER" not in json.dumps(record)


def test_a_subagents_write_in_the_window_is_the_sessions(home) -> None:
    _subagent(home, NEW, _put(90, "s", "the subagent's later write"))
    record, prompt = _score(home, _put(60, "a", "the session's"))
    assert _sent(prompt) == "the subagent's later write" and record["board_sent"] is True


def _bash(offset: float, tool_id: str, command: str) -> dict:
    return _tool(offset, tool_id, "Bash", command=command)


@pytest.mark.parametrize("rows", [
    [_cli(30, "b"), _put(60, "a", "copy")],
    [_put(60, "a", "copy"), _cli(3700, "b")],
    [_put(60, "a", "copy"), _bash(90, "b", "nx memory get --project threads --title marginalia > /tmp/b.md")],
    [_put(60, "a", "copy"), _bash(90, "b", "nx memory put v --project nexus --title note")],
    [_put(60, "a", "copy"), _tool(90, "d", "mcp__plugin_conexus_nexus__memory_delete", project="threads",
                                  title="halcyon")],
], ids=["command before it", "command after the hour", "a read", "a put to another project", "another entry deleted"])
def test_a_copy_nothing_may_have_written_over_is_sent(home, rows: list) -> None:
    record, prompt = _score(home, *rows)
    assert _sent(prompt) == "copy" and _recorded(record) == _as_sent("window_write", "copy")


_OVER = {
    "continued lines": "nx memory put - \\\n  --project threads \\\n  --title marginalia < /tmp/b.md",
    "one continuation": "nx memory put - \\\n  --project threads --title marginalia < /tmp/b.md",
    "inline content over lines": 'nx memory put "identity: i5\n## a\nstate: x" --project threads --title marginalia',
    "inline content with a separator": 'nx memory put "state: done; next: y" -p threads -t marginalia',
    "a substitution": 'nx memory put "$(cat /tmp/b.md | sed s/a/b/)" -p threads -t marginalia',
    "a redirect before the flags": "nx memory put - 2>&1 --project threads -t marginalia < /tmp/b.md",
    "the seat in a variable": 'S=marginalia; nx memory put - -p threads -t "$S" < /tmp/b.md',
    "the project in a variable": 'nx memory put - -p "$P" -t marginalia < /tmp/b.md',
    "another board": "nx memory put - --project threads --title halcyon < /tmp/b.md",
    "a delete": "nx memory delete --project threads --title marginalia --yes",
    "a delete by id": "nx memory delete --id 34452 --yes",
}


@pytest.mark.parametrize("command", _OVER.values(), ids=_OVER.keys())
def test_a_command_that_may_have_written_over_the_copy_keeps_it_back(home, command: str) -> None:
    record, prompt = _score(home, _put(60, "a", "copy"), _bash(90, "b", command))
    assert _recorded(record) == _as_kept_back("window_write", stale=True) and sc.NO_BOARD in prompt


@pytest.mark.parametrize("error", ["exit 1", "Error: refused"])
def test_a_command_that_failed_still_keeps_the_copy_back(home, error: str) -> None:
    record = _score(home, _put(60, "a", "copy"), _cli(90, "b"), _result(91, "b", error, error=True))[0]
    assert record["board_stale"] is True and record["board_sent"] is False


@pytest.mark.parametrize("change", [
    _tool(90, "d", "mcp__plugin_conexus_nexus__memory_delete", project="threads", title="marginalia"),
    _tool(90, "d", PUT, project="threads", title="marginalia-new", content="x", replaces="marginalia"),
    _tool(90, "d", "mcp__plugin_conexus_nexus__memory_consolidate", action="merge", project="threads"),
], ids=["deleted", "replaced", "consolidated"])
def test_a_tool_that_takes_the_entry_away_keeps_the_copy_back(home, change: dict) -> None:
    record = _score(home, _put(60, "a", "copy"), change)[0]
    assert _recorded(record) == _as_kept_back("window_write", stale=True)


# --- only what the session changed -----------------------------------------------------------------------------------

_LEFT = "identity: i5\n## ci\nstate: green\n\n## phase 3\nstate: still to ask\n\n### ribbon\nstate: parked\n"


def _sections(record: dict) -> tuple[int, int]:
    return record["board_sections_sent"], record["board_sections_total"]


def test_only_the_sections_that_are_new_or_changed_are_sent(home) -> None:
    new = _LEFT.replace("state: green", "state: red") + "\n# found\nstate: one more\n"
    record, prompt = _score(home, _put(60, "a", new), old=[_left(_LEFT)])
    assert _sent(prompt) == "## ci\nstate: red\n\n# found\nstate: one more"
    assert _sections(record) == (2, 4) and record["board_sent"] is True


@pytest.mark.parametrize("new", [_LEFT, _LEFT.replace("state: green", "state:   green\n")],
                         ids=["the same text", "spacing only"])
def test_a_rewrite_that_changes_no_section_sends_nothing(home, new: str) -> None:
    record, prompt = _score(home, _put(60, "a", new), old=[_left(_LEFT)])
    assert sc.NO_BOARD in prompt and _sections(record) == (0, 3)
    assert _recorded(record) == _as_kept_back("window_write")


@pytest.mark.parametrize("key", sorted(_IGNORED_KEYS))
def test_a_rewrite_that_only_bumps_a_line_the_board_ignores_sends_nothing(home, key: str) -> None:
    left = f"{key}: 1\n## ci\n{key}: 2\nstate: green\n## phase 3\n  {key.title()} : 3\nstate: parked\n"
    bumped = left.replace("1", "4").replace(": 2", ": 5").replace(" : 3", " : 6\n{key}: 7")
    record, prompt = _score(home, _put(60, "a", bumped.replace("{key}", key)), old=[_left(left)])
    assert sc.NO_BOARD in prompt and record["board_sent"] is False and record["board_sections_sent"] == 0


def test_the_base_is_the_old_sessions_last_write(home) -> None:
    old = [_left("## ci\nstate: older\n", -900), _put(-600, "later", "## ci\nstate: green\n")]
    record, prompt = _score(home, _put(60, "a", "## ci\nstate: green\n## new\nstate: x\n"), old=old)
    assert _sent(prompt) == "## new\nstate: x" and _sections(record) == (1, 2)


@pytest.mark.parametrize("old", [
    [],
    [_cli(-900, "b")],
    [_left(), _cli(-600, "b")],
    [_left(), _tool(-600, "d", "mcp__plugin_conexus_nexus__memory_delete", project="threads", title="marginalia")],
], ids=["the old session wrote none", "it wrote by command only", "a command came after", "it was deleted after"])
def test_with_no_trustworthy_base_nothing_is_sent(home, old: list) -> None:
    record, prompt = _score(home, _put(60, "a", "## ci\nstate: red\n"), old=old)
    assert sc.NO_BOARD in prompt and _sections(record) == (0, 1)
    assert _recorded(record) == _as_kept_back("window_write")


@pytest.mark.parametrize(("rows", "wrote"), [
    ([_cli(60, "b")], True),
    ([_bash(60, "b", "cat /tmp/b.md | nx memory put - --project threads --title marginalia 2>&1 | tail -2")], True),
    ([_cli(60, "b"), _result(61, "b", "exit 1", error=True)], False),
    ([_cli(60, "b", title="halcyon")], False),
    ([_bash(60, "b", "git commit -m 'nx memory put - -p threads -t marginalia'")], False),
    ([_cli(3700, "b")], False),
    ([_put(60, "a", "by the tool")], False),
], ids=["from a file", "from a pipe", "failed", "another board", "only mentioned", "after the hour", "by the tool"])
def test_the_record_says_when_the_session_wrote_its_board_by_command(home, rows: list, wrote: bool) -> None:
    record = _score(home, *rows)[0]
    assert record["command_board_write_in_window"] is wrote


# --- every other copy is kept back -----------------------------------------------------------------------------------

_KEPT_BACK = {
    "old session's copy": ([], [_put(-600, "c", "OLD-BOARD")], "old_session_write", False),
    "old copy, then a command by the old session": (
        [], [_put(-900, "a", "OLD-BOARD"), _cli(-600, "b")], "old_session_write", True),
    "old copy, then a command by the new session": (
        [_cli(60, "b")], [_put(-600, "a", "OLD-BOARD")], "old_session_write", True),
    "window copy written over by command": ([_put(60, "a", "NEW-BOARD"), _cli(90, "b")], None, "window_write", True),
    "written by command only": ([_cli(60, "b")], [], "none", False),
    "no write at all": ([], [], "none", False),
    "written after the hour": ([_put(3700, "a", "NEW-BOARD")], [], "none", False),
    "written before the hour": ([_put(-600, "a", "NEW-BOARD")], [], "none", False),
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
    record = _score(home, _put(60, "a", "another entry", **other), old=[])[0]
    assert _recorded(record) == _as_kept_back("none")


def test_a_window_cut_by_the_next_restart_bounds_the_board_too(home) -> None:
    home.restart(nonce="b" * 32, sid="33333333-next", old=NEW, written_at=START + 65, rows=[])
    record = _score(home, _put(200, "a", "after the next restart"), old=[])[0]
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


def test_the_rule_for_a_board_is_given_only_with_a_board(home, tmp_path) -> None:
    with_board = _score(home, _put(60, "a", "copy"))[1]
    without = _score(Home(tmp_path / "second"))[1]
    assert sc.BOARD_RULE in with_board and sc.NO_BOARD not in with_board
    assert sc.BOARD_RULE not in without and sc.NO_BOARD in without


def test_the_board_goes_to_the_judge_only(home) -> None:
    model = FakeModel()
    _score(home, _put(60, "a", "BOARD-MARKER"), model=model)
    assert "BOARD-MARKER" not in model.prompts[0] and "BOARD-MARKER" in model.prompts[1]


def test_a_secret_on_the_board_never_reaches_the_judge(home) -> None:
    secret = "Zq9SecretZq9"
    prompt = _score(home, _put(60, "a", f"## work\nstate: password: {secret}\nref: ghp_{secret}{secret}\n"))[1]
    assert secret not in prompt and "[redacted]" in _sent(prompt)


@pytest.mark.parametrize("heading", ["# phase 3", "## phase 3", "### phase 3"])
def test_a_key_marker_named_in_one_section_does_not_eat_the_next(home, heading: str) -> None:
    content = f"## redaction\nstate: -----BEGIN PRIVATE KEY----- is the marker\n{heading}\nstate: still to ask\n"
    prompt = _score(home, _put(60, "a", content))[1]
    assert f"[redacted]\n{heading}\nstate: still to ask" in _sent(prompt)


def test_a_board_over_the_cap_is_not_sent_and_the_record_says_it_was_cut(home) -> None:
    record, prompt = _score(home, _put(60, "a", "x" * (sc.BOARD_CAP + 500)))
    assert sc.NO_BOARD in prompt and record["board_cut"] is True
    assert _recorded(record) == _as_kept_back("window_write")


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
