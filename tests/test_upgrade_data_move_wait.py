# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx upgrade`` waits for the engine's RDR-229 stamp moves before it walks the ladder (nexus-880-upgrade-floor-wait).

A pre-8.7 store moved onto a current engine runs eight stamp moves at 4 s a chunk (7 to 10 minutes on a 100k-row store) and the
engine holds the boot floor (``/v1/status`` ``boot_floor.held`` false, ``missing`` naming ``gate3_latch``) until they finish. The
process-wide floor window (60 s, nexus-p2m1x.35) is right for every other command; ``nx upgrade`` waits on the engine's own move
progress instead. The clock, the sleep and the status read are injected, so a ten-minute wait runs in milliseconds and is exact.
"""
from __future__ import annotations

from collections.abc import Callable

import pytest

from nexus.upgrade_data_move_wait import DataMoveWaitError, wait_for_engine_data_moves

FLOOR_CLOSED = {"held": False, "missing": ["gate3_latch"]}
FLOOR_OPEN = {"held": True, "missing": []}


def _move(label: str, state: str, done: int | None = None, total: int | None = None) -> dict:
    return {"id": f"data-move:{label}", "what": f"{state}: {label}", "done": done, "total": total, "unit": "chunks"}


class World:
    """A fake clock whose status answers are a function of the time, with a recorder for what was printed."""

    def __init__(self, status_at: Callable[[float], dict | None]) -> None:
        self.t = 0.0
        self.status_at = status_at
        self.lines: list[tuple[float, str]] = []
        self.reads = 0

    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s

    def fetch(self) -> dict | None:
        self.reads += 1
        return self.status_at(self.t)

    def echo(self, line: str) -> None:
        self.lines.append((self.t, line))

    def run(self, **kw: float) -> None:
        wait_for_engine_data_moves(
            fetch_status=self.fetch, sleep=self.sleep, clock=self.clock, echo=self.echo, **kw,
        )


def _progressing(duration_s: float, chunk_s: float = 4.0, total: int = 87) -> Callable[[float], dict | None]:
    def at(t: float) -> dict | None:
        if t >= duration_s:
            return {"boot_floor": FLOOR_OPEN, "boot_work": []}
        done = int(t // chunk_s)
        return {
            "boot_floor": FLOOR_CLOSED,
            "boot_work": [
                _move("rdr229-stamp-catalog_document_chunks", "working", done, total),
                _move("rdr229-stamp-chunks", "queued"),
            ],
        }
    return at


def test_floor_already_open_returns_at_once_without_output() -> None:
    w = World(lambda t: {"boot_floor": FLOOR_OPEN, "boot_work": []})
    w.run()
    assert w.reads == 1 and w.t == 0.0 and w.lines == []


def test_engine_without_a_floor_or_unreachable_returns_at_once() -> None:
    for status in ({"boot_work": []}, None):
        w = World(lambda t, s=status: s)
        w.run()
        assert w.reads == 1 and w.lines == []


def test_waits_through_progressing_moves_until_the_floor_opens_and_never_goes_silent_for_ten_seconds() -> None:
    w = World(_progressing(duration_s=600.0))
    w.run()
    assert 600.0 <= w.t < 620.0, "returns at the first poll after the floor opens, not at a ceiling"
    stamps = [t for t, _ in w.lines]
    assert stamps and stamps[0] == 0.0
    assert max(b - a for a, b in zip(stamps, stamps[1:])) < 10.0, "a progress line at least every 10 s"
    assert any("rdr229-stamp-catalog_document_chunks" in line and "/87" in line for _, line in w.lines)
    assert any("queued" in line for _, line in w.lines)
    assert "open" in w.lines[-1][1], "the last line says the floor is open"


def test_a_wait_longer_than_the_stall_window_is_fine_while_a_count_advances() -> None:
    w = World(_progressing(duration_s=1800.0, chunk_s=60.0, total=100))
    w.run(stall_s=150.0)
    assert w.t >= 1800.0


def test_a_move_finishing_and_the_next_starting_counts_as_progress() -> None:
    def at(t: float) -> dict | None:
        if t >= 400.0:
            return {"boot_floor": FLOOR_OPEN, "boot_work": []}
        # the count of each move is flat for 100 s, but the working move changes every 100 s
        label = f"move-{int(t // 100)}"
        return {"boot_floor": FLOOR_CLOSED, "boot_work": [_move(label, "working", 5, 10)]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 400.0


def test_a_stalled_wait_fails_naming_the_move_and_pointing_at_doctor() -> None:
    def at(t: float) -> dict | None:
        done = min(int(t // 4), 20)   # advances for 80 s, then stops
        return {"boot_floor": FLOOR_CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", done, 87)]}

    w = World(at)
    with pytest.raises(DataMoveWaitError) as err:
        w.run(stall_s=150.0)
    text = str(err.value)
    assert "rdr229-stamp-chunks" in text and "nx doctor" in text and "20/87" in text
    assert 230.0 <= w.t < 250.0, "gives up one stall window after the last advance, not before and not at the ceiling"


def test_a_failed_move_fails_at_once() -> None:
    w = World(lambda t: {
        "boot_floor": FLOOR_CLOSED,
        "boot_work": [_move("rdr229-stamp-chunks", "failed", 3, 87), _move("p31-residue", "queued")],
    })
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    assert "rdr229-stamp-chunks" in str(err.value) and "failed" in str(err.value) and "nx doctor" in str(err.value)
    assert w.t == 0.0


def test_a_move_that_needs_an_operator_fails_at_once() -> None:
    w = World(lambda t: {
        "boot_floor": FLOOR_CLOSED,
        "boot_work": [_move("rdr229-stamp-chunks", "blocked", 3, 87)],
        "data_moves_need_operator_moves": [{"label": "rdr229-stamp-chunks", "retries": 20}],
    })
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    assert "rdr229-stamp-chunks" in str(err.value) and "nx doctor" in str(err.value)
    assert w.t == 0.0


def test_the_overall_ceiling_ends_a_wait_that_keeps_advancing() -> None:
    w = World(_progressing(duration_s=10**9, chunk_s=4.0, total=10**9))
    with pytest.raises(DataMoveWaitError) as err:
        w.run(ceiling_s=900.0)
    assert 900.0 <= w.t < 910.0 and "900" in str(err.value) and "nx doctor" in str(err.value)


def test_an_engine_that_stops_answering_fails_after_the_stall_window() -> None:
    w = World(lambda t: {"boot_floor": FLOOR_CLOSED, "boot_work": [_move("m", "working", 1, 9)]} if t < 30 else None)
    with pytest.raises(DataMoveWaitError) as err:
        w.run(stall_s=150.0)
    assert "answer" in str(err.value) and "nx doctor" in str(err.value)


@pytest.mark.parametrize("missing", [["restart"], ["pg_background"], ["gate3_latch", "restart"], ["p35b_list_missing"]])
def test_a_floor_no_wait_lifts_returns_at_once_and_says_what_it_waits_for(missing: list[str]) -> None:
    w = World(lambda t: {"boot_floor": {"held": False, "missing": missing}, "boot_work": []})
    w.run()
    assert w.reads == 1 and w.t == 0.0
    assert len(w.lines) == 1 and "no wait" in w.lines[0][1].lower()


def test_a_floor_that_becomes_unliftable_mid_wait_returns_without_failing() -> None:
    def at(t: float) -> dict | None:
        if t < 20.0:
            return {"boot_floor": FLOOR_CLOSED, "boot_work": [_move("m", "working", int(t), 99)]}
        return {"boot_floor": {"held": False, "missing": ["restart"]}, "boot_work": []}

    w = World(at)
    w.run()
    assert 20.0 <= w.t < 30.0
