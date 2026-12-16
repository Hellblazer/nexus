# SPDX-License-Identifier: AGPL-3.0-or-later
"""A ``needs_sam:`` line names an open ask (nexus-xmqr2): the parser keeps every such line, and a line that names no open
ask (free text, an ask the thread no longer holds, an ask whose answer record is ``sent``) is flagged in the SessionStart
board section and in ``nx ask list``. A ``waiting_on:`` hold and prose that mentions the user are never flagged. Pure: the
search and the answer-record read are handed in, as in ``test_console_threads_due.py``."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from nexus.console.threads import answer_title, needs_line_kinds, parse_session, record_statuses
from nexus.hooks.board_due import FREE_TEXT_HEADING, answer_statuses, due_lines
from tests.test_ask_cmd import World  # World is the nx ask test rig

PST = timezone(timedelta(hours=-8))
SID = "f1b056f7-28cb-4c4e-8a76-cbcf9a50a212"
IDENT = "i12"
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=PST)
NO_TITLE = lambda _t: None  # noqa: E731 -- a seam stand-in: no entry by title
SENT = json.dumps({"status": "sent"})

ENTRY = f"""identity: {IDENT}
## Free text
state: waiting
needs_sam: say go once the cloud dry-run is back
## Names an open ask
needs_sam: ask pick-port
ask: pick-port
asked: 2026-11-18T08:00Z
question: Which port?
context: Two are free.
option: 8080
option: 8081
reversible: yes
blocking: no
## Points at an ask that is gone
needs_sam: ask retired-ask
## Nothing
needs_sam: none
## Value on the next line
needs_sam:
  decide the label
## Hold only
waiting_on: sam
needs_sam: none
## Prose about the user
state: Sam should look at the deploy once it is green
needs_sam: none
"""


def _answer_title(entry: str = ENTRY) -> str:
    ask = next(a for t in parse_session("marlowe", entry).threads for a in t.asks)
    return answer_title(ask)


def _lines(entry: str = ENTRY, record=None) -> list[str]:
    return due_lines(SID, NOW, search=lambda _q: [{"title": "marlowe", "content": entry}], by_title=NO_TITLE, name="",
                     identity=IDENT, record=record)


def test_the_parser_keeps_every_needs_sam_line_and_drops_the_empty_ones() -> None:
    threads = {t.title: t for t in parse_session("marlowe", ENTRY).threads}
    assert threads["Free text"].needs_lines == ("say go once the cloud dry-run is back",)
    assert threads["Names an open ask"].needs_lines == ("ask pick-port",)
    assert threads["Points at an ask that is gone"].needs_lines == ("ask retired-ask",)
    assert threads["Nothing"].needs_lines == ()
    assert threads["Value on the next line"].needs_lines == ("decide the label",)
    assert threads["Hold only"].needs_lines == () and threads["Prose about the user"].needs_lines == ()
    # the legacy string folds the hold and the prose in, which is why the flag is not built from it
    assert threads["Hold only"].needs_sam and threads["Prose about the user"].needs_sam


def test_each_line_is_free_gone_open_or_answered() -> None:
    threads = {t.title: t for t in parse_session("marlowe", ENTRY).threads}
    sent = record_statuses({_answer_title(): {"content": SENT}})
    assert needs_line_kinds(threads["Free text"], {}) == (("say go once the cloud dry-run is back", "free"),)
    assert needs_line_kinds(threads["Points at an ask that is gone"], {}) == (("ask retired-ask", "gone"),)
    assert needs_line_kinds(threads["Names an open ask"], {}) == (("ask pick-port", "open"),)
    assert needs_line_kinds(threads["Names an open ask"], sent) == (("ask pick-port", "answered"),)
    # a record that is not "sent" leaves the ask open
    sending = record_statuses({_answer_title(): {"content": json.dumps({"status": "sending"})}})
    assert needs_line_kinds(threads["Names an open ask"], sending) == (("ask pick-port", "open"),)


def test_session_start_flags_free_text_and_a_pointer_to_no_ask_but_not_an_open_ask_a_hold_or_prose() -> None:
    lines = _lines(record=lambda _t: None)
    assert lines == [
        FREE_TEXT_HEADING.format(entry="marlowe"),
        "- Free text: needs_sam: say go once the cloud dry-run is back (free text)",
        "- Points at an ask that is gone: needs_sam: ask retired-ask (names no ask this thread holds)",
        "- Value on the next line: needs_sam: decide the label (free text)",
        "",
    ]
    assert "needs_sam: ask <id>" in lines[0] and "answered or gone" in lines[0]
    shown = "\n".join(lines)
    assert "pick-port" not in shown and "Hold only" not in shown and "Prose about the user" not in shown


def test_session_start_flags_a_pointer_whose_ask_is_answered_and_says_to_clear_it() -> None:
    seen: list[str] = []

    def record(title: str):
        seen.append(title)
        return {"title": title, "content": SENT}

    lines = _lines(record=record)
    assert "- Names an open ask: needs_sam: ask pick-port (that ask is answered)" in lines
    assert seen == [_answer_title()], "one read, of the one ask a line points at"
    assert "Clear each one (needs_sam: none)" in lines[0]


def test_a_pointer_to_an_ask_with_no_answer_record_is_open_and_with_no_record_reader_every_ask_reads_open() -> None:
    assert not any("pick-port" in line for line in _lines(record=lambda _t: None))
    assert not any("pick-port" in line for line in _lines(record=None))


def test_a_board_with_only_holds_prose_and_open_asks_prints_nothing_and_reads_no_answer_record() -> None:
    clean = f"identity: {IDENT}\n## " + "\n## ".join(
        p for p in ENTRY.split("## ")[1:] if p.startswith(("Nothing", "Hold only", "Prose about the user"))
    )
    reads: list[str] = []
    assert _lines(clean, record=lambda t: reads.append(t)) == []
    assert reads == []  # no pointer, no read
    assert answer_statuses(parse_session("marlowe", clean), lambda t: reads.append(t)) == {} and reads == []


def test_nx_ask_list_has_a_stale_group_for_free_text_gone_and_answered_lines_and_never_a_hold() -> None:
    w = World()
    w.t2.add("threads", "linda", ENTRY.replace(IDENT, "i9"))
    ask = next(a for t in parse_session("linda", ENTRY.replace(IDENT, "i9")).threads for a in t.asks)
    w.t2.add("asks", answer_title(ask), SENT)
    r = w.run("list")
    assert r.exit_code == 0, r.output
    stale = r.output[r.output.index("Stale needs_sam lines"):].split("\nNeeds-sam beads")[0].split("\nLint")[0]
    assert "(3)" not in stale.splitlines()[0] and "(4)" in stale.splitlines()[0]
    assert "linda / Free text: needs_sam: say go once the cloud dry-run is back (free text)" in stale
    assert "linda / Points at an ask that is gone: needs_sam: ask retired-ask (names no ask this thread holds)" in stale
    assert "linda / Names an open ask: needs_sam: ask pick-port (that ask is answered)" in stale
    assert "Hold only" not in stale and "Prose about the user" not in stale
    # the legacy group keeps its meaning (everything that waits on the user) and its heading
    assert "Legacy asks (" in r.output and "name no open ask" not in r.output.split("Stale needs_sam")[0]
    data = json.loads(w.run("list", "--json").output)
    assert {(x["thread"], x["kind"]) for x in data["stale_needs"]} == {
        ("Free text", "free"), ("Points at an ask that is gone", "gone"), ("Names an open ask", "answered"),
        ("Value on the next line", "free"),
    }


def test_nx_ask_list_does_not_flag_a_pointer_to_an_open_ask() -> None:
    w = World()
    w.t2.add("threads", "linda", ENTRY.replace(IDENT, "i9"))
    data = json.loads(w.run("list", "--json").output)
    assert ("Names an open ask", "open") not in {(x["thread"], x["kind"]) for x in data["stale_needs"]}
    assert all(x["thread"] != "Names an open ask" for x in data["stale_needs"])
