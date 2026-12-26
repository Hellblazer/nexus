"""SPDX-License-Identifier: AGPL-3.0-or-later

What ``scripts/score_continuations.py`` sends the judge of the session's board entry, and what it records about it
(nexus-wxwk3): which copy of the entry is taken as the one that stood at the end of the window, how it is redacted
and cut, and how the entry is read through ``nx``. The fixtures are those of ``test_score_continuations.py``.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nexus.commands import memory as memory_commands
from tests.scripts.test_score_continuations import (
    NEW, NONCE, OLD, T0, FakeModel, FakeStore, Home, _executable, _record, _result, _rows, _run, _tool, sc)

PUT = "mcp__plugin_conexus_nexus__memory_put"
#: The window of ``_rows()``: it opens at the restart prompt, ten seconds after T0.
START, END = T0 + 10, T0 + 10 + 3600


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


class BoardStore(FakeStore):
    """A store whose board entry is *content*, last written at *updated*."""

    def __init__(self, content: str | None = None, updated: float = END - 100) -> None:
        super().__init__()
        self.content, self.updated = content, updated
        self.asked: list[str] = []

    def board(self, seat: str) -> tuple[str, float] | None:
        self.asked.append(seat)
        return None if self.content is None else (self.content, self.updated)


def _put(offset: float, tool_id: str, content: str, title: str = "marginalia", project: str = "threads") -> dict:
    return _tool(offset, tool_id, PUT, project=project, title=title, content=content)


def _board_of(model: FakeModel) -> str:
    """The board section of the judging prompt."""
    return model.prompts[1].split("\n<board>\n", 1)[1].split("\n</board>", 1)[0]


def _scored(home: Home, *puts: dict, store: BoardStore | None = None, old: list[dict] | None = None,
            **restart) -> tuple[str, str]:
    """Score one restart whose session made *puts*; returns (board_source, the board the judge was sent)."""
    home.restart(rows=[_rows()[0], *puts], **restart)
    if old is not None:
        home.transcript(OLD, old)
    store, model = store or BoardStore(), FakeModel()
    _run(home, store, model, now=T0 + 90_000)
    return _record(store)["board_source"], _board_of(model)


def _subagent(home: Home, sid: str, *rows: dict) -> None:
    directory = home.projects / "-repo" / sid / "subagents"
    directory.mkdir(parents=True)
    (directory / "agent-x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


# --- which copy of the entry ---------------------------------------------------------------------------------------


def test_the_last_write_in_the_window_is_the_board(home) -> None:
    source, board = _scored(home, _put(60, "a", "first write"), _put(90, "b", "second write"),
                            store=BoardStore("what the store holds"), old=[_put(-600, "c", "the old session's")])
    assert (source, board) == ("window_write", "second write")


def test_a_write_in_the_window_needs_no_read_of_the_store(home) -> None:
    store = BoardStore("what the store holds")
    _scored(home, _put(60, "a", "written"), store=store)
    assert store.asked == []


@pytest.mark.parametrize("offset", [-600, 3700], ids=["before the window", "after the window"])
def test_a_write_outside_the_window_is_not_taken_for_one_inside(home, offset: int) -> None:
    source, board = _scored(home, _put(offset, "a", "outside"), store=BoardStore("what the store holds"))
    assert (source, board) == ("store_current", "what the store holds")


def test_a_subagents_write_in_the_window_counts(home) -> None:
    home.restart(rows=[_rows()[0], _put(60, "a", "the session's")])
    _subagent(home, NEW, _put(90, "s", "the subagent's later write"))
    store, model = BoardStore(), FakeModel()
    _run(home, store, model)
    assert _board_of(model) == "the subagent's later write"


@pytest.mark.parametrize("refusal", [
    _result(91, "b", "hook refused", error=True),
    _result(91, "b", "Error: the write removes the identity line"),
], ids=["flagged by the harness", "said by the tool"])
def test_a_refused_write_is_not_the_board(home, refusal: dict) -> None:
    source, board = _scored(home, _put(60, "a", "landed"), _result(61, "a", "Stored: [1] threads/marginalia"),
                            _put(90, "b", "refused"), refusal)
    assert (source, board) == ("window_write", "landed")


@pytest.mark.parametrize("other", [{"title": "marginalia-2"}, {"title": "halcyon"}, {"project": "nexus"}])
def test_a_write_to_another_entry_is_not_the_board(home, other: dict) -> None:
    source, _board = _scored(home, _put(60, "a", "another entry", **other))
    assert source == "none"


@pytest.mark.parametrize("updated", [START - 5000, END], ids=["long before", "as the window ends"])
def test_the_stored_entry_is_used_when_it_was_last_written_by_the_window_end(home, updated: float) -> None:
    store = BoardStore("what the store holds", updated)
    source, board = _scored(home, store=store, old=[_put(-600, "c", "the old session's")])
    assert (source, board) == ("store_current", "what the store holds")
    assert store.asked == ["marginalia"]


def test_a_stored_entry_written_after_the_window_gives_way_to_the_old_sessions_last_write(home) -> None:
    store = BoardStore("written later", END + 1)
    source, board = _scored(home, store=store, old=[_put(-900, "a", "earlier"), _put(-600, "b", "last before")])
    assert (source, board) == ("old_session_write", "last before")


def test_the_old_sessions_subagent_writes_count(home) -> None:
    home.restart(rows=[_rows()[0]])
    home.transcript(OLD, [_put(-900, "a", "earlier")])
    _subagent(home, OLD, _put(-600, "s", "the old subagent's"))
    store, model = BoardStore(), FakeModel()
    _run(home, store, model)
    assert (_record(store)["board_source"], _board_of(model)) == ("old_session_write", "the old subagent's")


@pytest.mark.parametrize("content", [None, "written later"], ids=["no entry", "entry written later"])
def test_with_no_copy_the_judge_is_told_there_is_no_board(home, content: str | None) -> None:
    source, board = _scored(home, store=BoardStore(content, END + 1))
    assert source == "none" and board == sc.NO_BOARD


def test_a_window_cut_by_the_next_restart_bounds_the_board_too(home) -> None:
    home.restart(nonce="b" * 32, sid="33333333-next", old=NEW, written_at=START + 65, rows=[])
    source, _board = _scored(home, _put(200, "a", "after the next restart"),
                             store=BoardStore("written after it", START + 100))
    assert source == "none"


def test_a_receipt_with_no_seat_has_no_board(home) -> None:
    home.restart(seat="", rows=[_rows()[0], _put(60, "a", "written")])
    store, model = BoardStore("what the store holds"), FakeModel()
    _run(home, store, model)
    record = json.loads(store.records[f"i5-{NONCE}"])
    assert record["board_source"] == "none" and store.asked == [] and _board_of(model) == sc.NO_BOARD


def test_a_board_that_cannot_be_read_leaves_the_restart_pending(home) -> None:
    class Down(BoardStore):
        def board(self, seat: str):
            raise sc.StoreError("engine unreachable")

    home.restart(rows=[_rows()[0]])
    store = Down()
    lines = _run(home, store, FakeModel())
    assert store.records == {} and "engine unreachable" in lines[0]


# --- a later write whose content the transcript does not hold ------------------------------------------------------


def _cli(offset: float, tool_id: str, title: str = "marginalia") -> dict:
    """A board write by command: the content comes from a file, so the transcript does not have it."""
    return _tool(offset, tool_id, "Bash", command=f"nx memory put - --project threads --title '{title}' < /tmp/b.md")


def _stale(home: Home, *rows: dict, old: list[dict] | None = None, store: BoardStore | None = None) -> tuple:
    home.restart(rows=[_rows()[0], *rows])
    if old is not None:
        home.transcript(OLD, old)
    store = store or BoardStore()
    _run(home, store, FakeModel())
    record = _record(store)
    return record["board_source"], record["board_stale"]


@pytest.mark.parametrize(("old", "new"), [
    ([_put(-900, "a", "copy"), _cli(-600, "b")], []),
    ([_put(-900, "a", "copy")], [_cli(60, "b")]),
], ids=["by the old session", "by the new session"])
def test_an_old_copy_written_over_by_command_is_used_and_marked_stale(home, old: list, new: list) -> None:
    assert _stale(home, *new, old=old) == ("old_session_write", True)


def test_a_write_in_the_window_written_over_by_command_is_marked_stale(home) -> None:
    assert _stale(home, _put(60, "a", "copy"), _cli(90, "b")) == ("window_write", True)


@pytest.mark.parametrize("rows", [
    [_cli(30, "b"), _put(60, "a", "copy")],
    [_put(60, "a", "copy"), _cli(90, "b", title="halcyon")],
    [_put(60, "a", "copy"), _cli(90, "b"), _result(91, "b", "exit 1", error=True)],
    [_put(60, "a", "copy"), _cli(3700, "b")],
], ids=["before the copy", "another entry", "refused", "after the window"])
def test_a_copy_nothing_wrote_over_is_not_stale(home, rows: list) -> None:
    assert _stale(home, *rows) == ("window_write", False)


def test_the_stored_entry_is_never_stale(home) -> None:
    assert _stale(home, _cli(60, "b"), store=BoardStore("with the command's write in it")) == ("store_current", False)


# --- what is sent --------------------------------------------------------------------------------------------------


def test_the_board_goes_to_the_judge_only(home) -> None:
    home.restart(rows=[_rows()[0], _put(60, "a", "BOARD-MARKER")])
    store, model = BoardStore(), FakeModel()
    _run(home, store, model)
    assert "BOARD-MARKER" not in model.prompts[0] and "BOARD-MARKER" in model.prompts[1]


def test_the_judge_is_told_that_a_carried_item_is_held(home) -> None:
    home.restart(rows=[_rows()[0]])
    model = FakeModel()
    _run(home, BoardStore(), model)
    said = " ".join(model.prompts[1].split())
    assert "was carried forward on purpose: it is held, not dropped" in said
    assert "or no board is available" in said


@pytest.mark.parametrize("source", ["window_write", "store_current", "old_session_write"])
def test_a_secret_on_the_board_never_reaches_the_judge(home, source: str) -> None:
    secret = "Zq9SecretZq9"
    content = f"## work\nstate: password: {secret}\nref: ghp_{secret}{secret}\n"
    puts = [_put(60, "a", content)] if source == "window_write" else []
    old = [_put(-600, "c", content)] if source == "old_session_write" else None
    store = BoardStore(content if source == "store_current" else None)
    got, board = _scored(home, *puts, store=store, old=old)
    assert got == source and secret not in board and "[redacted]" in board


def test_a_key_marker_named_in_one_thread_does_not_eat_the_next(home) -> None:
    content = "## redaction\nstate: -----BEGIN PRIVATE KEY----- is the marker\n## phase 3\nstate: still to ask\n"
    _source, board = _scored(home, _put(60, "a", content))
    assert "## phase 3\nstate: still to ask" in board


def test_a_long_board_is_cut_and_says_so(home) -> None:
    _source, board = _scored(home, _put(60, "a", "x" * (sc.BOARD_CAP + 500)))
    assert len(board) <= sc.BOARD_CAP and board.endswith(sc.BOARD_CUT)


def test_a_board_as_long_as_the_largest_live_one_is_whole(home) -> None:
    content = "y" * 24_000
    _source, board = _scored(home, _put(60, "a", content))
    assert board == content


# --- what is recorded ----------------------------------------------------------------------------------------------


def test_a_record_that_never_reached_the_judge_names_no_board(home) -> None:
    home.restart(rows=[_rows()[0], _put(60, "a", "written")])
    store = BoardStore()
    _run(home, store, FakeModel(classify_error="rate limited"))
    assert _record(store)["board_source"] == "none"


def test_a_record_of_version_5_is_due_again_under_rescore(home) -> None:
    assert sc.SCORER_VERSION == "6"
    home.restart(rows=_rows())
    store = BoardStore()
    store.records[f"marginalia-{NONCE}"] = json.dumps({"status": "scored", "scorer_version": "5", "threads": []})
    assert _run(home, store, FakeModel()) == [], "not without --rescore"
    _run(home, store, FakeModel(), rescore=True)
    assert _record(store)["scorer_version"] == "6"


# --- reading the entry through nx ----------------------------------------------------------------------------------


def _listing(monkeypatch, *entries: tuple[str, str]) -> str:
    """What ``nx memory list --project threads`` prints for *entries* of (title, timestamp): the real command."""
    rows = [{"id": n, "project": "threads", "title": title, "agent": None, "timestamp": stamp}
            for n, (title, stamp) in enumerate(entries, 1)]

    @contextlib.contextmanager
    def handle():
        yield SimpleNamespace(memory=SimpleNamespace(list_entries=lambda **_kw: rows))

    monkeypatch.setattr(memory_commands, "t2_handle", handle)
    done = CliRunner().invoke(memory_commands.list_cmd, ["--project", "threads"])
    assert done.exit_code == 0, done.output
    return done.output


def _fake_nx(tmp_path: Path, listing: str, content: str = "the entry", get_error: str = "") -> str:
    return _executable(tmp_path / "nx", f"""
import sys
args = sys.argv[1:]
assert args[args.index("--project") + 1] == "threads"
if args[1] == "list":
    sys.stdout.write({listing!r})
elif {get_error!r}:
    sys.exit({get_error!r})
else:
    assert "--not-chosen" in args
    print({content!r})
""")


def test_the_nx_store_reads_the_entry_and_when_it_was_written(tmp_path, monkeypatch) -> None:
    listing = _listing(monkeypatch, ("delos-e7 (i1479)", "2026-12-25T18:00:00Z"),
                       ("delos-e7", "2026-12-25T19:00:00Z"))
    store = sc.NxStore(_fake_nx(tmp_path, listing))
    assert store.board("delos-e7") == ("the entry\n", T0 + 3600)
    assert store.board("delos-e7 (i1479)") == ("the entry\n", T0)


def test_an_entry_that_only_prefix_matches_is_no_entry(tmp_path, monkeypatch) -> None:
    listing = _listing(monkeypatch, ("delos-e7", "2026-12-25T18:00:00Z"))
    assert sc.NxStore(_fake_nx(tmp_path, listing)).board("delos") is None


@pytest.mark.parametrize("said", ["Error: entry not found",
                                  "Error: Ambiguous title prefix - 2 entries match 'delos' in project 'threads':"])
def test_an_absent_entry_is_no_entry(tmp_path, said: str) -> None:
    assert sc.NxStore(_fake_nx(tmp_path, "", get_error=said)).board("delos") is None


def test_an_nx_failure_on_the_board_is_a_store_error(tmp_path) -> None:
    nx = _fake_nx(tmp_path, "", get_error="Error: storage service unreachable")
    with pytest.raises(sc.StoreError, match="unreachable"):
        sc.NxStore(nx).board("delos")
