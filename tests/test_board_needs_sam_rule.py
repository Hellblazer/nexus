# SPDX-License-Identifier: AGPL-3.0-or-later
"""A ``needs_sam:`` line names an open ask (nexus-xmqr2): the parser keeps every such line, and a line that names no open
ask is flagged as free text in the SessionStart board section and in ``nx ask list``'s legacy group. Pure: the search is
handed in, as in ``test_console_threads_due.py``."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from nexus.console.threads import parse_session
from nexus.hooks.board_due import FREE_TEXT_HEADING, due_lines
from tests.test_ask_cmd import World, entry_row  # noqa: F401 -- World is the nx ask test rig

PST = timezone(timedelta(hours=-8))
SID = "f1b056f7-28cb-4c4e-8a76-cbcf9a50a212"
IDENT = "i12"
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=PST)
NO_TITLE = lambda _t: None  # noqa: E731 -- a seam stand-in: no entry by title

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
"""


def _lines(entry: str = ENTRY) -> list[str]:
    return due_lines(SID, NOW, search=lambda _q: [{"title": "marlowe", "content": entry}], by_title=NO_TITLE, name="",
                     identity=IDENT)


def test_the_parser_keeps_every_needs_sam_line_and_drops_the_empty_ones() -> None:
    threads = {t.title: t for t in parse_session("marlowe", ENTRY).threads}
    assert threads["Free text"].needs_lines == ("say go once the cloud dry-run is back",)
    assert threads["Names an open ask"].needs_lines == ("ask pick-port",)
    assert threads["Points at an ask that is gone"].needs_lines == ("ask retired-ask",)
    assert threads["Nothing"].needs_lines == ()
    assert threads["Value on the next line"].needs_lines == ("decide the label",)


def test_session_start_flags_free_text_and_a_pointer_to_no_ask_but_not_a_pointer_to_an_open_ask() -> None:
    lines = _lines()
    assert lines == [
        FREE_TEXT_HEADING.format(entry="marlowe"),
        "- Free text: needs_sam: say go once the cloud dry-run is back",
        "- Points at an ask that is gone: needs_sam: ask retired-ask",
        "- Value on the next line: needs_sam: decide the label",
        "",
    ]
    assert not any("pick-port" in line for line in lines)
    assert "needs_sam: ask <id>" in lines[0]


def test_a_board_with_only_pointers_to_open_asks_or_none_prints_nothing() -> None:
    clean = f"identity: {IDENT}\n## " + "\n## ".join(
        p for p in ENTRY.split("## ")[1:] if p.startswith(("Names an open ask", "Nothing"))
    )
    assert _lines(clean) == []


def test_nx_ask_list_names_the_legacy_group_as_lines_that_name_no_open_ask() -> None:
    w = World()
    w.t2.add("threads", "linda", ENTRY.replace(IDENT, "i9"))
    r = w.run("list")
    assert r.exit_code == 0, r.output
    legacy = r.output[r.output.index("Legacy asks"):].splitlines()
    assert "name no open ask" in legacy[0]
    shown = "\n".join(legacy)
    assert "say go once the cloud dry-run is back" in shown
    assert "ask retired-ask" in shown
    # the pointer to a block the thread holds is an ask, listed with the asks and not as a legacy line
    assert "ask pick-port" not in shown
