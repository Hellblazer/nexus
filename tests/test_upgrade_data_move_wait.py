# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx upgrade`` waits for the engine's RDR-229 stamp moves before it walks the ladder (nexus-880-upgrade-floor-wait).

A pre-8.7 store moved onto a current engine runs its stamp moves (without the pause between chunks on a local engine launched by
8.8.0 or later) and the
engine holds the boot floor (``/v1/status`` ``boot_floor.held`` false) until they finish. The process-wide floor window (60 s,
nexus-p2m1x.35) is right for every other command; ``nx upgrade`` waits on the engine's own progress instead, and restarts the engine
once when the stamp moves are done and it asks (the P3.5b changesets apply only at boot). The documented ladder, from the engine's
``BootFloorTest`` and ``Rdr229P40BootFloorHalfStampedTest``:

    [gate3_latch, name_key_drop_move]  stamp moves run
    [gate3_latch, name_key_drop_move]  every stamp move complete, boot_work ``rdr229-restart``, still refusing
    -- one restart --
    [name_key_drop_move]               the worker has the drop move to do
    held                               collection routes serve

The clock, the sleep, the status read and the restart are injected, so a ten-minute wait runs in milliseconds and is exact.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import UTC, datetime
from collections.abc import Callable
from pathlib import Path

import pytest

from nexus import upgrade_data_move_wait as wait_mod
from nexus.collection_errors import _BOOT_FLOOR_ENGINE_BUILD
from nexus.db.gateway_backoff import BOOT_FLOOR_PERMANENT_MISSING
from nexus.upgrade_data_move_wait import DataMoveWaitError, wait_for_engine_data_moves

CLOSED = {"held": False, "missing": ["gate3_latch", "name_key_drop_move"]}
OPEN = {"held": True, "missing": []}
MOVE = "rdr229-stamp-catalog_document_chunks"
#: The wall time the fake clock's zero stands for: the engine's ``last_attempt_at`` and ``next_retry_at`` are wall-clock text.
WALL0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC).timestamp()


def _move(label: str, state: str, done: int | None = None, total: int | None = None, **extra) -> dict:
    return {"id": f"data-move:{label}", "what": f"{state}: {label}", "done": done, "total": total, "unit": "chunks", **extra}


class World:
    """A fake clock; status answers are a function of the time and the world (so a restart can change them); every read costs
    ``latency`` seconds; a restart blocks until the clock passes ``restart_s`` after it began."""

    def __init__(self, status_at: Callable[["World", float], dict | None], *, latency: float = 0.0, restart_s: float = 60.0,
                 restart_failure: str | None = None) -> None:
        self.t = 0.0
        self.status_at = status_at
        self.latency = latency
        self.lines: list[tuple[float, str]] = []
        self.reads = 0
        self.restart_s = restart_s
        self.restart_failure = restart_failure
        self.restart_calls = 0
        self.restarted_at: float | None = None
        self._restart_began: float | None = None
        self._gate = threading.Event()

    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s
        if self.restarted_at is None and self._restart_began is not None and self.t >= self._restart_began + self.restart_s:
            self.restarted_at = self.t
            self._gate.set()

    def fetch(self) -> dict | None:
        self.reads += 1
        status = self.status_at(self, self.t)
        self.t += self.latency
        return status

    def restart(self) -> str | None:
        self.restart_calls += 1
        self._restart_began = self.t
        assert self._gate.wait(10.0), "the fake clock never reached the end of the restart"
        return self.restart_failure

    def echo(self, line: str) -> None:
        self.lines.append((self.t, line))

    def run(self, *, with_restart: bool = True, **kw: float) -> None:
        wait_for_engine_data_moves(
            fetch_status=self.fetch, restart=self.restart if with_restart else None, sleep=self.sleep, clock=self.clock,
            echo=self.echo, wall_clock=self.wall_clock, **kw,
        )

    def wall_clock(self) -> float:
        return WALL0 + self.t

    def max_gap(self) -> float:
        stamps = [t for t, _ in self.lines]
        return max((b - a for a, b in zip(stamps, stamps[1:])), default=0.0)


def _progressing(duration_s: float, chunk_s: float = 4.0, total: int = 87) -> Callable[[World, float], dict | None]:
    def at(_w: World, t: float) -> dict | None:
        if t >= duration_s:
            return {"boot_floor": OPEN, "boot_work": []}
        return {
            "boot_floor": CLOSED,
            "boot_work": [_move(MOVE, "working", int(t // chunk_s), total), _move("rdr229-stamp-chunks", "queued")],
        }
    return at


def _ladder(stamp_s: float = 600.0, boot_s: float = 40.0, drop_s: float = 30.0) -> Callable[[World, float], dict | None]:
    """The engine's documented ladder for a store with rows, as a function of the time and of when the restart finished."""
    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is None:
            if t < stamp_s:
                return {"boot_floor": CLOSED, "boot_work": [_move(MOVE, "working", int(t // 4), 150), _move("rdr229-stamp-chunks", "queued")]}
            return {"boot_floor": CLOSED, "boot_work": [{"id": "rdr229-restart", "what": "restart the engine once: it applies the P3.5b changesets"}]}
        since = t - w.restarted_at
        if since < boot_s:
            return None   # the new process is starting
        if since < boot_s + drop_s:
            return {"boot_floor": {"held": False, "missing": ["name_key_drop_move"]},
                    "boot_work": [_move("rdr229-name-key-drop", "working", int(since), 99)]}
        return {"boot_floor": OPEN, "boot_work": []}
    return at


def test_floor_already_open_returns_at_once_without_output() -> None:
    w = World(lambda w, t: {"boot_floor": OPEN, "boot_work": []})
    w.run()
    assert w.reads == 1 and w.t == 0.0 and w.lines == []


def test_engine_without_a_floor_returns_at_once() -> None:
    w = World(lambda w, t: {"boot_work": []})
    w.run()
    assert w.reads == 1 and w.lines == []


def test_a_first_read_that_gets_no_answer_is_retried_and_then_the_wait_goes_on() -> None:
    def at(w: World, t: float) -> dict | None:
        return None if t < 6.0 else {"boot_floor": CLOSED, "boot_work": [_move(MOVE, "working", int(t), 99)]} if t < 40.0 else {"boot_floor": OPEN, "boot_work": []}

    w = World(at)
    w.run()
    assert w.t >= 40.0, "the wait did not give up on the engine that answered at 6 s"


def test_an_engine_that_never_answers_is_not_waited_for_beyond_the_grace_and_says_so() -> None:
    w = World(lambda w, t: None)
    w.run(first_read_grace_s=20.0)
    assert 20.0 <= w.t < 25.0 and w.lines, "a line while it retried"
    assert w.max_gap() < 10.0
    assert "no engine answered" in w.lines[-1][1] and "nothing to wait for" in w.lines[-1][1], "the return says why, not only the log"


def test_the_documented_ladder_restarts_the_engine_once_and_returns_only_when_held() -> None:
    w = World(_ladder(), latency=0.5, restart_s=70.0)
    w.run()
    assert w.restart_calls == 1
    assert w.restarted_at is not None and w.restarted_at >= 670.0, "restarted when the stamp moves were done, not before"
    final = w.status_at(w, w.t)
    assert final is not None and final["boot_floor"]["held"] is True, "returned only with the floor held"
    assert w.t >= w.restarted_at + 70.0, "waited past the restart: through the new process's start and the drop move"
    texts = [line for _, line in w.lines]
    assert any("Restarting it now" in x for x in texts) and any("restarting the engine (" in x for x in texts)
    assert any("name_key_drop_move" in x or "rdr229-name-key-drop" in x for x in texts), "the post-restart wait is described"
    assert "open" in texts[-1]


def test_no_gap_between_lines_reaches_ten_seconds_through_the_stamp_the_restart_and_the_boot() -> None:
    for latency in (0.0, 0.5, 2.9):
        w = World(_ladder(), latency=latency, restart_s=70.0)
        w.run()
        assert w.max_gap() < 10.0, f"read latency {latency}: a gap of {w.max_gap():.1f} s"


def test_a_read_latency_of_a_third_of_a_second_no_longer_costs_the_print_budget() -> None:
    w = World(_progressing(duration_s=300.0), latency=0.34)
    w.run()
    assert w.max_gap() < 10.0


def test_an_outage_prints_and_is_measured_from_the_first_failed_read() -> None:
    def at(w: World, t: float) -> dict | None:
        if t < 100.0:
            return {"boot_floor": CLOSED, "boot_work": [_move(MOVE, "working", int(t // 4), 999)]}
        if t < 130.0:
            return {"boot_floor": CLOSED, "boot_work": [_move(MOVE, "working", 25, 999)]}   # flat for 30 s
        return None

    w = World(at)
    with pytest.raises(DataMoveWaitError) as err:
        w.run(stall_s=150.0)
    assert "answer" in str(err.value) and "nx doctor" in str(err.value)
    assert 280.0 <= w.t < 290.0, f"150 s after the first failed read at 130 s, not after the last advance (gave up at {w.t})"
    assert w.max_gap() < 10.0, "lines through the outage"
    assert any("has not answered" in line for _, line in w.lines)


def test_waits_through_progressing_moves_until_the_floor_opens() -> None:
    w = World(_progressing(duration_s=600.0))
    w.run()
    assert 600.0 <= w.t < 620.0, "returns at the first poll after the floor opens, not at a ceiling"
    assert any(MOVE in line and "/87" in line for _, line in w.lines)
    assert any("queued" in line for _, line in w.lines)
    assert "open" in w.lines[-1][1]


def test_a_wait_longer_than_the_stall_window_is_fine_while_a_count_advances() -> None:
    w = World(_progressing(duration_s=1800.0, chunk_s=60.0, total=100))
    w.run(stall_s=150.0)
    assert w.t >= 1800.0


def test_a_move_finishing_and_the_next_starting_counts_as_progress() -> None:
    def at(w: World, t: float) -> dict | None:
        if t >= 400.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [_move(f"move-{int(t // 100)}", "working", 5, 10)]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 400.0


def test_a_text_that_changes_is_progress_for_a_move_with_no_count() -> None:
    """A validation CALL and a retry say how long in their text and have no count: a changing ``what`` is not a stall."""
    def at(w: World, t: float) -> dict | None:
        if t >= 1000.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [{"id": f"data-move:{MOVE}", "what": f"working: {MOVE}, validating for {int(t // 60)} min", "done": 5, "total": 10}]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 1000.0


def test_a_move_waiting_for_an_index_build_is_not_stalled() -> None:
    def at(w: World, t: float) -> dict | None:
        if t >= 900.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-name-key-drop", "blocked", reason_class="waiting_for_builds")]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 900.0


def test_a_stalled_wait_fails_naming_the_move_and_pointing_at_doctor() -> None:
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", min(int(t // 4), 20), 87)]}   # stops at 80 s

    w = World(at)
    with pytest.raises(DataMoveWaitError) as err:
        w.run(stall_s=150.0)
    text = str(err.value)
    assert "rdr229-stamp-chunks" in text and "nx doctor" in text and "20/87" in text
    assert 230.0 <= w.t < 250.0, "gives up one stall window after the last advance"


def test_the_engines_own_stalled_state_fails_at_once() -> None:
    w = World(lambda w, t: {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "stalled", 3, 87)]})
    with pytest.raises(DataMoveWaitError, match="rdr229-stamp-chunks stalled"):
        w.run()
    assert w.t == 0.0


def test_a_failed_move_fails_at_once() -> None:
    w = World(lambda w, t: {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "failed", 3, 87), _move("p31-residue", "queued")]})
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    assert "rdr229-stamp-chunks" in str(err.value) and "failed" in str(err.value) and "nx doctor" in str(err.value)
    assert w.t == 0.0


def test_a_move_that_needs_an_operator_fails_at_once() -> None:
    w = World(lambda w, t: {
        "boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "blocked", 3, 87)],
        "data_moves_need_operator_moves": [{"label": "rdr229-stamp-chunks", "retries": 20}],
    })
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    assert "rdr229-stamp-chunks" in str(err.value) and "nx doctor" in str(err.value) and w.t == 0.0


def test_the_overall_ceiling_ends_a_wait_that_keeps_advancing() -> None:
    w = World(_progressing(duration_s=10**9, chunk_s=4.0, total=10**9))
    with pytest.raises(DataMoveWaitError) as err:
        w.run(ceiling_s=900.0)
    assert 900.0 <= w.t < 910.0 and "900" in str(err.value) and "nx doctor" in str(err.value)


def test_a_failed_restart_fails_the_wait_with_its_text() -> None:
    w = World(_ladder(), restart_s=20.0, restart_failure="The storage service did not restart after the upgrade: X.")
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    assert "did not restart" in str(err.value) and "nx doctor" in str(err.value)
    assert w.restart_calls == 1


def test_a_restart_that_raises_is_a_failed_restart() -> None:
    def boom() -> str | None:
        raise OSError("no supervisor")

    w = World(_ladder())
    with pytest.raises(DataMoveWaitError, match="no supervisor"):
        wait_for_engine_data_moves(fetch_status=w.fetch, restart=boom, sleep=w.sleep, clock=w.clock, echo=w.echo)


def test_the_engine_is_not_restarted_while_a_stamp_move_still_runs() -> None:
    """The engine publishes ``rdr229-restart`` only when every stamp move is complete; the client checks anyway."""
    def at(w: World, t: float) -> dict | None:
        if t >= 100.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [
            {"id": "rdr229-restart", "what": "restart the engine once"}, _move("rdr229-stamp-chunks", "working", int(t), 999),
        ]}

    w = World(at)
    w.run()
    assert w.restart_calls == 0


@pytest.mark.parametrize("swap_state", ["working", "queued", "blocked", "paused"])
@pytest.mark.parametrize("swap", ["rdr229-swap-chunks", "rdr229-swap-taxonomy_centroids"])
def test_the_engine_is_not_restarted_while_a_swap_move_is_open(swap: str, swap_state: str) -> None:
    """nexus-880-upgrade-floor-wait (swap race): the restart that fired while ``rdr229-swap-chunks`` was mid-run widened the gap after the
    stamp move's ``on_complete`` and left the swap's own ``on_complete`` to fail on a new autovacuum. An open swap holds the restart in any
    state; once it is done the one restart goes ahead."""
    swap_done_at = 100.0

    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is not None:
            return {"boot_floor": OPEN, "boot_work": []}
        work: list[dict] = [{"id": "rdr229-restart", "what": "restart the engine once"}]
        if t < swap_done_at:
            work.append(_move(swap, swap_state, 5, 10))
        return {"boot_floor": CLOSED, "boot_work": work}

    w = World(at, restart_s=10.0)
    w.run(stall_s=500.0)
    assert w.restart_calls == 1
    assert w._restart_began is not None and w._restart_began >= swap_done_at


def test_the_engine_is_not_restarted_while_any_move_is_working() -> None:
    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is not None:
            return {"boot_floor": OPEN, "boot_work": []}
        work: list[dict] = [{"id": "rdr229-restart", "what": "restart the engine once"}]
        if t < 100.0:
            work.append(_move("rdr229-p41-idnn-topic_assignments", "working", 5, 10))
        return {"boot_floor": CLOSED, "boot_work": work}

    w = World(at, restart_s=10.0)
    w.run(stall_s=500.0)
    assert w.restart_calls == 1 and w._restart_began is not None and w._restart_began >= 100.0


#: The moves the status listed as ``queued`` (``the worker has not reached it yet``) when the floor asked for the restart in the 7.99.0
#: start of upgrade rehearsal nmFw8F ("6 more queued"). The worker runs them in registration order after the stamp moves and none of them
#: needs the restart, so a queue behind an idle worker must not hold it (it did not before this change either).
_QUEUED_AT_RESTART = (
    "rdr229-p31-residue-catalog-documents", "rdr229-quarantine-origin-id", "rdr229-p41-idnn-chunk_orphaned_at",
    "rdr229-p41-idnn-catalog_document_chunks", "rdr229-p41-idnn-topic_assignments", "rdr229-reembed-source-model",
)


def test_the_restart_is_asked_with_moves_still_queued_and_it_happens() -> None:
    """The real 7.99.0 sequence: ``rdr229-stamp-chunks`` runs with six moves queued behind it, then the stamp is done, the engine publishes
    ``rdr229-restart`` while the six are still queued, and the wait restarts the engine at once instead of waiting for moves that run
    after it (a stall failure on every start)."""
    def queued() -> list[dict]:
        return [_move(m, "queued", 0, 0) for m in _QUEUED_AT_RESTART]

    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is not None:
            since = t - w.restarted_at
            if since < 10.0:
                return None
            if since < 70.0:
                return {"boot_floor": {"held": False, "missing": ["name_key_drop_move"]},
                        "boot_work": [_move("rdr229-p41-idnn-catalog_document_chunks", "working", int(since), 87), *queued()[:-1]]}
            return {"boot_floor": OPEN, "boot_work": []}
        if t < 60.0:
            return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", int(t * 13), 861), *queued()]}
        return {"boot_floor": CLOSED, "boot_work": [{"id": "rdr229-restart", "what": "restart the engine once"}, *queued()]}

    w = World(at, restart_s=10.0)
    w.run(stall_s=150.0)
    assert w.restart_calls == 1
    assert w._restart_began is not None and 60.0 <= w._restart_began < 70.0
    assert any("collection routes are open" in line for _, line in w.lines)


def test_a_completed_move_listed_as_runs_complete_does_not_hold_the_restart() -> None:
    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is not None:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [
            {"id": "rdr229-restart", "what": "restart the engine once"}, _move("rdr229-swap-chunks", "runs complete", 10, 10),
        ]}

    w = World(at, restart_s=10.0)
    w.run()
    assert w.restart_calls == 1 and w._restart_began == 0.0


def test_a_second_request_for_a_restart_is_not_obeyed_and_ends_in_the_stall_failure() -> None:
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": CLOSED, "boot_work": [{"id": "rdr229-restart", "what": "restart the engine once"}]}

    w = World(at, restart_s=10.0)
    with pytest.raises(DataMoveWaitError, match="second restart"):
        w.run(stall_s=150.0)
    assert w.restart_calls == 1


def test_restart_alone_in_missing_asks_for_the_restart_too() -> None:
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": OPEN, "boot_work": []} if w.restarted_at else {"boot_floor": {"held": False, "missing": ["restart"]}, "boot_work": []}

    w = World(at, restart_s=10.0)
    w.run()
    assert w.restart_calls == 1


def test_the_unattended_run_waits_for_the_moves_never_restarts_and_says_what_does() -> None:
    """restart=None is the lockstep hook's detached run (P0, nexus-f3yqd: only a person's own `nx upgrade` restarts the service). It still
    waits while the stamp moves run; when the engine asks for its one restart it says so and returns, and the ladder defers."""
    w = World(_ladder(stamp_s=300.0), latency=0.5)
    w.run(with_restart=False)
    assert w.restart_calls == 0 and w.restarted_at is None
    assert 300.0 <= w.t < 320.0, "waited through the stamp moves, returned when the engine asked"
    assert any("waiting for the engine's data moves" in line for _, line in w.lines), "progress lines while it waited"
    last = w.lines[-1][1]
    assert "needs one restart" in last and "nx daemon service stop" in last and "interactive `nx upgrade`" in last, last


@pytest.mark.parametrize("entry", ["leaf-index-pass", "id-unique-index-pass", "pci-reconcile"])
def test_an_index_pass_after_the_restart_is_not_a_stall(entry: str) -> None:
    """Critic S2: after the restart the floor stays closed with no move around it and an index pass whose count is flat for longer than
    the stall window (one long CREATE INDEX). It is bounded by the ceiling, not by the stall rule."""
    def at(w: World, t: float) -> dict | None:
        if t >= 600.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [{"id": entry, "what": "building the leaf indexes", "done": 0, "total": 3}]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 600.0


def test_the_ceiling_still_bounds_an_index_pass_that_never_ends() -> None:
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": CLOSED, "boot_work": [{"id": "leaf-index-pass", "what": "building the leaf indexes", "done": 0, "total": 3}]}

    w = World(at)
    with pytest.raises(DataMoveWaitError, match="did not finish"):
        w.run(stall_s=150.0, ceiling_s=900.0)


def test_a_held_index_condition_is_not_work_and_still_stalls() -> None:
    """``id-unique-index-held`` is a standing condition the engine reports, not an index build in progress."""
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": CLOSED, "boot_work": [{"id": "id-unique-index-held", "what": "held: a twin", "done": 0, "total": 1}]}

    w = World(at)
    with pytest.raises(DataMoveWaitError, match="stopped progressing"):
        w.run(stall_s=150.0)


def test_the_engine_gets_five_minutes_to_bind_after_the_restart_this_wait_ordered() -> None:
    """Liquibase runs before the engine binds HTTP, so the silence after our restart is longer than one during the moves; the
    150 s outage allowance applies elsewhere."""
    w = World(_ladder(boot_s=200.0), latency=0.5, restart_s=70.0)
    w.run()
    final = w.status_at(w, w.t)
    assert final is not None and final["boot_floor"]["held"] is True, "waited through a 200 s boot (over the 150 s allowance)"
    assert w.max_gap() < 10.0

    w = World(_ladder(boot_s=400.0), latency=0.5, restart_s=70.0)
    with pytest.raises(DataMoveWaitError, match="stopped answering"):
        w.run()
    assert w.restarted_at is not None and 295.0 <= w.t - w.restarted_at < 320.0, "gave up 300 s after the restart returned"


def test_without_a_restart_callable_the_wait_still_returns_the_floor_held() -> None:
    w = World(_progressing(duration_s=60.0))
    w.run(with_restart=False)
    assert w.t >= 60.0


def test_the_unwaitable_set_is_the_two_client_tables_and_not_restart() -> None:
    assert wait_mod._UNWAITABLE == BOOT_FLOOR_PERMANENT_MISSING | _BOOT_FLOOR_ENGINE_BUILD
    assert "restart" not in wait_mod._UNWAITABLE and "gate3_latch" not in wait_mod._UNWAITABLE


@pytest.mark.parametrize("cause", sorted(wait_mod._UNWAITABLE))
def test_a_floor_no_wait_lifts_returns_at_once_and_says_what_it_waits_for(cause: str) -> None:
    w = World(lambda w, t: {"boot_floor": {"held": False, "missing": ["gate3_latch", cause]}, "boot_work": []})
    w.run()
    assert w.reads == 1 and w.t == 0.0 and w.restart_calls == 0
    assert len(w.lines) == 1 and "no wait" in w.lines[0][1].lower()


def test_a_floor_that_becomes_unliftable_mid_wait_returns_without_failing() -> None:
    def at(w: World, t: float) -> dict | None:
        if t < 20.0:
            return {"boot_floor": CLOSED, "boot_work": [_move("m", "working", int(t), 99)]}
        return {"boot_floor": {"held": False, "missing": ["pg_background"]}, "boot_work": []}

    w = World(at)
    w.run()
    assert 20.0 <= w.t < 30.0


def test_held_false_with_nothing_missing_is_not_an_open_floor() -> None:
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": OPEN if t >= 30.0 else {"held": False, "missing": []}, "boot_work": []}

    w = World(at)
    w.run()
    assert w.t >= 30.0


def test_entries_sharing_an_id_with_unlike_counts_do_not_break_the_signature() -> None:
    status = {"boot_work": [{"id": "x", "what": "working: x", "done": None}, {"id": "x", "what": "working: x", "done": 3, "step": {"done": 1}}]}
    assert wait_mod._signature(status, ["gate3_latch"])


def test_the_bounded_read_gives_up_on_a_lookup_that_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def blocked(**_kw):
        release.wait(5.0)
        return {"boot_floor": OPEN}

    monkeypatch.setattr("nexus.db.http_engine_status.fetch_engine_status", blocked)
    started = time.monotonic()
    assert wait_mod.fetch_status_bounded(0.2) is None
    assert time.monotonic() - started < 2.0
    release.set()


def test_the_bounded_read_returns_a_quick_answer_and_asks_with_a_three_second_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: dict = {}

    def quick(**kw):
        asked.update(kw)
        return {"boot_floor": OPEN}

    monkeypatch.setattr("nexus.db.http_engine_status.fetch_engine_status", quick)
    assert wait_mod.fetch_status_bounded(2.0) == {"boot_floor": OPEN}
    assert asked == {"timeout": 3.0, "mint_deadline_s": 3.0}


# -- a lock wait at on_complete is retried by the engine, not terminal (nexus-880-upgrade-floor-wait, swap race) --

SWAP = "rdr229-swap-chunks"
#: The engine's wait after the third failure and each one after it: ``min(30 s * 2^(retries - 1), 15 min)`` (``MoveRetryPolicy.backoff``), so
#: 120 s at retry 3, then 240, 480, and 900 from retry 6.
BACKOFF_S = (120.0, 240.0, 480.0, 900.0)
FIXTURE = Path(__file__).parent / "fixtures" / "data_moves_need_operator_status" / "paged.json"


def _iso(offset_s: float) -> str:
    return datetime.fromtimestamp(WALL0 + offset_s, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _need_operator(**over: object) -> dict:
    """The engine's entry, from the fixture the doctor's tests and the Java status test share (``paged.json``): the swap's ``on_complete``
    lost the lock three times."""
    item = json.loads(FIXTURE.read_text())["data_moves_need_operator_moves"][0]
    assert item["label"] == SWAP and item["step"] == "on_complete" and item["sqlstate"] == "55P03" and item["bound_ms"] == 700
    item.update(over)
    return item


def _retrying(
    open_at: float, *, over: dict | None = None, extra_work: Callable[[float], list[dict]] | None = None, swap_state: str = "blocked",
    static: bool = False,
) -> Callable[[World, float], dict | None]:
    """The swap parked on a lock wait at ``on_complete`` until *open_at*, then the floor opens. Unless *static*, the engine retries on its
    backoff: each attempt that fails raises ``retries`` and ``last_attempt_at`` and sets ``next_retry_at`` by the engine's backoff (:data:`BACKOFF_S`); a
    *static* entry never changes (an engine that stopped retrying)."""
    def at(_w: World, t: float) -> dict | None:
        if t >= open_at:
            return {"boot_floor": OPEN, "boot_work": []}
        retries, last, nxt, step = 3, 0.0, BACKOFF_S[0], 0
        while not static and nxt <= t:
            last, retries, step = nxt, retries + 1, step + 1
            nxt = last + BACKOFF_S[min(step, len(BACKOFF_S) - 1)]
        item = _need_operator(**({"retries": retries, "last_attempt_at": _iso(last), "next_retry_at": _iso(nxt)} | (over or {})))
        return {
            "boot_floor": CLOSED,
            "boot_work": [_move(SWAP, swap_state, 10, 10), *(extra_work(t) if extra_work else [])],
            "data_moves_need_operator": True,
            "data_moves_need_operator_labels": [SWAP],
            "data_moves_need_operator_moves": [item],
        }
    return at


def test_a_lock_wait_at_on_complete_is_waited_out_past_the_stall_window_and_shows_the_retry() -> None:
    w = World(_retrying(open_at=600.0))
    w.run(stall_s=150.0)
    assert w.t >= 600.0
    lines = [line for _, line in w.lines]
    assert any("retrying after a lock wait" in line and SWAP in line and "retry 3" in line and "next attempt in" in line for line in lines)
    assert any(f"retry {n}" in line for line in lines for n in (4, 5)), "the count the engine reports moves with each attempt"
    assert any("collection routes are open" in line for line in lines)
    assert w.max_gap() < 10.0


@pytest.mark.parametrize("sqlstate", ["55P03", "57014"])
def test_a_lock_wait_or_a_statement_timeout_at_on_complete_is_a_wait(sqlstate: str) -> None:
    """The engine's ``isTimeout`` treats the two alike; both carry the bound they missed."""
    w = World(_retrying(open_at=400.0, over={"sqlstate": sqlstate}))
    w.run()
    assert w.t >= 400.0


@pytest.mark.parametrize("over", [
    {"sqlstate": "55P03", "bound_ms": None},   # the move's own refusal (MoveRetryPolicy.boundMs): nothing was waited on, waiting clears nothing
    {"sqlstate": "57014", "bound_ms": None},
    {"sqlstate": "40001"},                     # not a timeout
    {"sqlstate": None},
    {"sqlstate": "55P03", "step": None},       # a process that has not seen the failure: no step to trust
    {"sqlstate": "55P03", "step": "verification"},
])
def test_any_other_needs_operator_entry_stays_terminal(over: dict) -> None:
    w = World(_retrying(open_at=600.0, over=over))
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    assert SWAP in str(err.value) and "needs an operator" in str(err.value) and w.t == 0.0


@pytest.mark.parametrize("build_pass", ["leaf-index-pass", "id-unique-index-pass", "pci-reconcile"])
def test_an_index_build_that_reappears_during_a_lock_wait_does_not_end_the_wait(build_pass: str) -> None:
    """Each failed ``on_complete`` retry ends the index builds (``terminates_index_builds``), and the engine rebuilds them: the pass shows in
    ``boot_work`` for a stretch of the wait. The entry is still a lock wait, and the wait goes on to the success."""
    def build(t: float) -> list[dict]:
        return [{"id": build_pass, "what": "building", "done": 0, "total": 3}] if 100.0 <= t < 250.0 else []

    w = World(_retrying(open_at=700.0, extra_work=build))
    w.run()
    assert w.t >= 700.0
    assert any("collection routes are open" in line for _, line in w.lines)


def test_a_lock_wait_while_the_swap_is_working_and_a_retry_runs_is_a_wait() -> None:
    """``retry_in_progress`` true: a retry runs now, so ``next_retry_at`` is already past. The entry has not advanced yet and is not stale."""
    w = World(_retrying(open_at=900.0, swap_state="working", static=True,
                        over={"retry_in_progress": True, "retries": 3, "next_retry_at": _iso(30.0)}))
    w.run(stall_s=150.0)
    assert w.t >= 900.0
    assert any("an attempt is running now" in line for _, line in w.lines)


def test_a_lock_wait_entry_that_stops_retrying_fails_pointing_at_doctor_and_the_lock_holders() -> None:
    """Static count and ``last_attempt_at`` and a ``next_retry_at`` more than the slack in the past: the engine is not retrying."""
    w = World(_retrying(open_at=10**9, static=True))
    with pytest.raises(DataMoveWaitError) as err:
        w.run()
    text = str(err.value)
    assert SWAP in text and "nx doctor" in text and "pg_stat_activity" in text and "chunks leaf" in text
    assert BACKOFF_S[0] + wait_mod.RETRY_SLACK_S <= w.t < BACKOFF_S[0] + wait_mod.RETRY_SLACK_S + 10.0


def test_a_lock_wait_whose_only_advance_is_last_attempt_at_is_not_stale() -> None:
    """The retry count stays at 3 and ``next_retry_at`` is long past; only ``last_attempt_at`` moves, on every read. That is progress, so the
    entry is not stale even though the slack past ``next_retry_at`` has run out."""
    def at(_w: World, t: float) -> dict | None:
        if t >= 600.0:
            return {"boot_floor": OPEN, "boot_work": []}
        item = _need_operator(retries=3, last_attempt_at=_iso(t), next_retry_at=_iso(30.0))
        return {"boot_floor": CLOSED, "boot_work": [_move(SWAP, "blocked", 10, 10)], "data_moves_need_operator": True,
                "data_moves_need_operator_labels": [SWAP], "data_moves_need_operator_moves": [item]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 600.0


def test_a_lock_wait_whose_next_attempt_is_late_by_less_than_the_slack_is_not_stale() -> None:
    """``next_retry_at`` is 100 s; the engine's retry lands at 145 s, 45 s late (a busy worker cycle). Nothing advances in between, and the
    move is still retrying."""
    def at(_w: World, t: float) -> dict | None:
        if t >= 200.0:
            return {"boot_floor": OPEN, "boot_work": []}
        if t < 145.0:
            item = _need_operator(retries=3, last_attempt_at=_iso(0.0), next_retry_at=_iso(100.0))
        else:
            item = _need_operator(retries=4, last_attempt_at=_iso(145.0), next_retry_at=_iso(145.0 + 240.0))
        return {"boot_floor": CLOSED, "boot_work": [_move(SWAP, "blocked", 10, 10)], "data_moves_need_operator": True,
                "data_moves_need_operator_labels": [SWAP], "data_moves_need_operator_moves": [item]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 200.0


def test_a_lock_wait_that_retries_for_the_whole_backoff_ladder_is_not_stale() -> None:
    """The backoff reaches 15 minutes; a move quiet that long between attempts is healthy while ``next_retry_at`` is ahead."""
    w = World(_retrying(open_at=3600.0))
    w.run(stall_s=150.0)
    assert w.t >= 3600.0


def test_the_lock_wait_exemption_covers_its_own_progress_not_another_stuck_move() -> None:
    """A healthy lock wait must not hide another move that stands still: its 150 s rule still runs."""
    def other(_t: float) -> list[dict]:
        return [_move("rdr229-p41-idnn-topic_assignments", "working", 5, 10)]

    w = World(_retrying(open_at=10**9, extra_work=other))
    with pytest.raises(DataMoveWaitError, match="stopped progressing"):
        w.run(stall_s=150.0)
    assert 150.0 <= w.t < 170.0


def test_a_second_entry_that_is_not_a_lock_wait_still_fails_the_wait() -> None:
    def at(w: World, t: float) -> dict | None:
        status = _retrying(open_at=600.0)(w, t)
        assert status is not None
        status["data_moves_need_operator_moves"].append(_need_operator(label="rdr229-stamp-chunks", sqlstate="40001"))
        return status

    w = World(at)
    with pytest.raises(DataMoveWaitError, match="rdr229-stamp-chunks"):
        w.run()


def test_the_ceiling_still_bounds_a_lock_wait_that_never_clears() -> None:
    w = World(_retrying(open_at=10**9))
    with pytest.raises(DataMoveWaitError, match="did not finish within"):
        w.run(ceiling_s=1000.0)
    assert 1000.0 <= w.t < 1100.0


# -- the restart is this process's to hold only when this process restarts (nexus-880-upgrade-floor-wait, swap race) --

def test_the_unattended_run_returns_at_the_ask_while_moves_are_working() -> None:
    """``restart=None``: nothing this run does restarts the engine, so a working move or an open swap does not hold the answer. It says the
    restart is left to the user and returns, as before the swap-race change."""
    def at(w: World, t: float) -> dict | None:
        return {"boot_floor": CLOSED, "boot_work": [
            {"id": "rdr229-restart", "what": "restart the engine once"}, _move(SWAP, "working", 5, 10), _move("rdr229-reembed-source-model", "working", 1, 9),
            {"id": "leaf-index-pass", "what": "building unique id indexes", "done": 1, "total": 4},
        ]}

    w = World(at)
    w.run(with_restart=False)
    assert w.restart_calls == 0 and w.t == 0.0
    assert "needs one restart" in w.lines[-1][1] and "interactive `nx upgrade`" in w.lines[-1][1]


def test_the_engine_is_not_restarted_while_the_leaf_index_pass_builds() -> None:
    """The swap registers only after the leaf builds (``LeafIndexPass``), and a restart that applies a changeset ends a build in flight so
    it restarts from zero. The pass needs no restart to progress (it waits on gate 1 only), so the wait holds the restart until it ends."""
    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is not None:
            return {"boot_floor": OPEN, "boot_work": []}
        work: list[dict] = [{"id": "rdr229-restart", "what": "restart the engine once"}]
        if t < 100.0:
            work.append({"id": "leaf-index-pass", "what": "building unique id indexes", "done": int(t // 20), "total": 8, "unit": "indexes"})
        return {"boot_floor": CLOSED, "boot_work": work}

    w = World(at, restart_s=10.0)
    w.run(stall_s=500.0)
    assert w.restart_calls == 1 and w._restart_began is not None and w._restart_began >= 100.0


# -- swap-autovacuum: an on_complete that waits only on autovacuum is a plain blocked move, retried every 60 s --

#: The engine's attempts after a real strike: 30 s doubling to 15 min (``MoveRetryPolicy.backoff``); the autovacuum-only cadence is a fixed 60 s.
_LADDER_ATTEMPTS_S = (0.0, 30.0, 90.0, 210.0, 450.0, 930.0, 1830.0)


def _blocked_swap(attempts_at: Callable[[float], int], open_at: float, *, words: str = "") -> Callable[[World, float], dict | None]:
    """The swap as a plain ``blocked:`` move (no needs-an-operator entry), its public text carrying the retry count the engine writes
    (``MoveReasons.publicForm``: ``retry N: on_complete did not complete sqlstate=55P03``) and *words* after it."""
    def at(_w: World, t: float) -> dict | None:
        if t >= open_at:
            return {"boot_floor": OPEN, "boot_work": []}
        entry = _move(SWAP, "blocked", 10, 10)
        entry["what"] = f"blocked: retry {attempts_at(t)}: on_complete did not complete sqlstate=55P03{words}"
        return {"boot_floor": CLOSED, "boot_work": [entry]}
    return at


def test_an_autovacuum_only_move_retried_every_60_s_is_not_a_stall_for_thirty_minutes_without_any_exemption() -> None:
    """The engine's cadence alone keeps the client's 150 s rule satisfied: the text carries no autovacuum words, so only the count moving counts."""
    w = World(_blocked_swap(lambda t: 1 + int(t // 60), open_at=1800.0))
    w.run(stall_s=150.0)
    assert w.t >= 1800.0
    assert any("collection routes are open" in line for _, line in w.lines)


def test_the_backoff_ladder_of_a_real_strike_does_stall_the_same_move() -> None:
    """The contrast: attempts at 0, 30, 90, 210, 450 s leave the text still for 240 s between the fourth and the fifth, so the wait ends at
    about t=360 s. That is what the ladder did to an autovacuum-blocked move before the 60 s cadence."""
    w = World(_blocked_swap(lambda t: sum(1 for a in _LADDER_ATTEMPTS_S if a <= t), open_at=1800.0))
    with pytest.raises(DataMoveWaitError, match="stopped progressing"):
        w.run(stall_s=150.0)
    assert 350.0 <= w.t < 380.0


def test_a_move_whose_public_text_says_it_is_blocked_by_autovacuum_is_not_stalled_while_its_count_advances_slowly() -> None:
    """Belt and braces for a slow worker cycle: the words in the public text exempt the move from the 150 s stall rule while the retry count
    goes on advancing, here at the ladder's gaps (up to 480 s) that the 60 s cadence replaced."""
    w = World(_blocked_swap(lambda t: sum(1 for a in _LADDER_ATTEMPTS_S if a <= t), open_at=900.0, words="; blocked by autovacuum"))
    w.run(stall_s=150.0)
    assert w.t >= 900.0


def test_the_autovacuum_exemption_lapses_when_the_retry_count_stands_still() -> None:
    """A frozen text: the worker stopped, so the count never moves. The exemption ends after 600 s and the stall rule 150 s later."""
    w = World(_blocked_swap(lambda _t: 3, open_at=10**9, words="; blocked by autovacuum"))
    with pytest.raises(DataMoveWaitError, match="stopped progressing"):
        w.run(stall_s=150.0)
    assert 600.0 <= w.t < 800.0


def test_a_real_strike_after_a_long_autovacuum_chain_does_not_stall_the_8_0_client() -> None:
    """The mixed sequence: 25 autovacuum retries at 60 s, then real strikes on the ladder from its first rung (30 s doubling), the text
    carrying no autovacuum words after the first real strike. Every gap is inside the 150 s rule; the engine that
    keyed the ladder on the row's count would have waited 15 min from the first strike."""
    strike_at = (1500.0, 1530.0, 1590.0, 1710.0)   # the 26th..29th attempts: 30 s, 60 s, 120 s gaps

    def count(t: float) -> int:
        return 1 + int(min(t, 1500.0) // 60) + sum(1 for a in strike_at[1:] if a <= t)

    def at(_w: World, t: float) -> dict | None:
        if t >= 1840.0:
            return {"boot_floor": OPEN, "boot_work": []}
        entry = _move(SWAP, "blocked", 10, 10)
        words = "; blocked by autovacuum" if t < 1500.0 else ""
        entry["what"] = f"blocked: retry {count(t)}: on_complete did not complete sqlstate=55P03{words}"
        return {"boot_floor": CLOSED, "boot_work": [entry]}

    w = World(at)
    w.run(stall_s=150.0)
    assert w.t >= 1840.0


def test_the_autovacuum_exemption_covers_its_own_move_not_another_stuck_one() -> None:
    def at(w: World, t: float) -> dict | None:
        status = _blocked_swap(lambda _t: 3, open_at=10**9, words="; blocked by autovacuum")(w, t)
        assert status is not None
        status["boot_work"].append(_move("rdr229-p41-idnn-topic_assignments", "working", 5, 10))
        return status

    w = World(at)
    with pytest.raises(DataMoveWaitError, match="stopped progressing"):
        w.run(stall_s=150.0)
    assert 150.0 <= w.t < 170.0


def test_the_ceiling_still_bounds_a_move_blocked_by_autovacuum() -> None:
    w = World(_blocked_swap(lambda t: 1 + int(t // 60), open_at=10**9, words="; blocked by autovacuum"))
    with pytest.raises(DataMoveWaitError, match="did not finish within"):
        w.run(ceiling_s=1000.0)
    assert 1000.0 <= w.t < 1100.0


# --- the wait's own phase split (nexus-zzbtl, 6e A2) -----------------------------------------------------------------------------
#
# The wait derives phases from what it sees on each poll of /v1/status: the move that is working, an index pass of the engine,
# the engine not answering, the restart it ran itself. A poll's state holds until the next poll, so a phase is exact to one
# poll_s. Time it cannot attribute is "unsplit".

_PHASE_LINE = re.compile(r"^data-move phase (.+): (\d+\.\d)s$")
_TOTAL_LINE = re.compile(r"^data-move wait total: (\d+\.\d)s$")


def _phases(w: World) -> dict[str, float]:
    out: dict[str, float] = {}
    for _, line in w.lines:
        if (m := _PHASE_LINE.match(line)) is not None:
            assert m.group(1) not in out, "one line per phase"
            out[m.group(1)] = float(m.group(2))
    return out


def _total(w: World) -> float:
    totals = [float(m.group(1)) for _, line in w.lines if (m := _TOTAL_LINE.match(line)) is not None]
    assert len(totals) == 1, "exactly one total line"
    return totals[0]


def _split_ladder(w: World, t: float) -> dict | None:
    """100 s of the stamp move, 40 s of the swap move, the restart (10 s, we run it), 6 s of silence while the engine boots, a 20 s
    leaf index pass, 30 s of PCI builds with the swap-less floor still closed, then open."""
    if w.restarted_at is None:
        if t < 100.0:
            return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", int(t), 100)]}
        if t < 140.0:
            return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "runs complete"),
                                                         _move("rdr229-swap-chunks", "working", int(t), 140)]}
        return {"boot_floor": CLOSED, "boot_work": [{"id": "rdr229-restart", "what": "restart the engine once"}]}
    since = t - w.restarted_at
    if since < 6.0:
        return None
    if since < 26.0:
        return {"boot_floor": CLOSED, "boot_work": [{"id": "leaf-index-pass", "what": "building"}]}
    if since < 56.0:
        return {"boot_floor": CLOSED, "boot_work": [{"id": "pci-reconcile", "what": "building"}]}
    return {"boot_floor": OPEN, "boot_work": []}


def test_the_split_names_each_move_the_restart_the_silence_and_each_index_pass() -> None:
    w = World(_split_ladder, restart_s=10.0)
    w.run(poll_s=1.0)
    p = _phases(w)
    assert p["rdr229-stamp-chunks"] == pytest.approx(100.0, abs=1.0)
    assert p["rdr229-swap-chunks"] == pytest.approx(40.0, abs=1.0)
    assert p["engine-restart"] == pytest.approx(10.0, abs=1.0)
    assert p["engine-unanswered"] == pytest.approx(6.0, abs=1.0)
    assert p["leaf-index-pass"] == pytest.approx(20.0, abs=1.0)
    assert p["pci-reconcile"] == pytest.approx(30.0, abs=1.0)


def test_the_phases_add_up_to_the_wait_total_and_the_total_is_the_wait() -> None:
    w = World(_split_ladder, restart_s=10.0)
    w.run(poll_s=1.0)
    p = _phases(w)
    assert sum(p.values()) == pytest.approx(_total(w), abs=0.2), "every second of the wait is in one phase, unsplit included"
    assert _total(w) == pytest.approx(w.t, abs=0.2), "the total runs from the wait's start to its return"
    assert "unsplit" in p, "the time it cannot attribute has a line, even at zero"


def test_the_phase_lines_come_before_the_done_line_and_are_one_line_each() -> None:
    w = World(_split_ladder, restart_s=10.0)
    w.run(poll_s=1.0)
    texts = [line for _, line in w.lines]
    assert "open" in texts[-1], "the done line stays last"
    first, last = min(i for i, x in enumerate(texts) if x.startswith("data-move ")), max(i for i, x in enumerate(texts) if x.startswith("data-move "))
    assert last < len(texts) - 1 and all(x.startswith("data-move ") for x in texts[first:last + 1])


def test_time_the_wait_cannot_attribute_is_unsplit_and_not_a_guessed_move() -> None:
    # the floor is closed and the engine reports no move and no pass: nothing to name
    def at(w: World, t: float) -> dict | None:
        if t < 30.0:
            return {"boot_floor": CLOSED, "boot_work": []}
        return {"boot_floor": OPEN, "boot_work": []}

    w = World(at)
    w.run(poll_s=1.0)
    p = _phases(w)
    assert p == {"unsplit": pytest.approx(30.0, abs=1.0)}
    assert _total(w) == pytest.approx(30.0, abs=1.0)


@pytest.mark.parametrize(
    ("what", "suffix"),
    [("queued: rdr229-swap-chunks", "queued"), ("blocked: retry 2: on_complete did not complete", "blocked"),
     ("validating for 40 s: rdr229-swap-chunks", "validating")],
)
def test_a_move_that_is_queued_blocked_or_validating_has_its_own_phase(what: str, suffix: str) -> None:
    def at(w: World, t: float) -> dict | None:
        if t < 30.0:
            return {"boot_floor": CLOSED, "boot_work": [{"id": "data-move:rdr229-swap-chunks", "what": what, "done": None}]}
        return {"boot_floor": OPEN, "boot_work": []}

    w = World(at)
    w.run(poll_s=1.0)
    assert _phases(w) == {"unsplit": 0.0, f"rdr229-swap-chunks:{suffix}": pytest.approx(30.0, abs=1.0)}


def test_a_working_move_outranks_a_blocked_one_and_a_blocked_one_outranks_a_queued_one() -> None:
    def at(w: World, t: float) -> dict | None:
        if t >= 30.0:
            return {"boot_floor": OPEN, "boot_work": []}
        work = [_move("b-queued", "queued"), _move("a-blocked", "blocked")]
        if t < 10.0:
            work.append(_move("c-working", "working", 1, 9))
        return {"boot_floor": CLOSED, "boot_work": work}

    w = World(at)
    w.run(poll_s=1.0)
    p = _phases(w)
    assert p["c-working"] == pytest.approx(10.0, abs=1.0) and p["a-blocked:blocked"] == pytest.approx(20.0, abs=1.0)
    assert "b-queued:queued" not in p


def test_several_index_passes_at_once_are_named_from_all_of_them_in_a_fixed_order() -> None:
    def at(w: World, t: float) -> dict | None:
        if t >= 20.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [{"id": "pci-reconcile", "what": "x"}, {"id": "leaf-index-pass", "what": "y"}]}

    w = World(at)
    w.run(poll_s=1.0)
    assert _phases(w)["leaf-index-pass+pci-reconcile"] == pytest.approx(20.0, abs=1.0)


def test_the_per_leaf_moves_of_one_family_are_one_phase() -> None:
    def at(w: World, t: float) -> dict | None:
        if t >= 30.0:
            return {"boot_floor": OPEN, "boot_work": []}
        leaf = int(t // 10) + 1
        entry = _move(f"rdr229-fkvalidate-chunks-leaf-{leaf}", "working", 1, 9)
        if t >= 20.0:
            entry = _move(f"rdr229-fkvalidate-chunks-leaf-{leaf}", "blocked")
        return {"boot_floor": CLOSED, "boot_work": [entry]}

    w = World(at)
    w.run(poll_s=1.0)
    p = _phases(w)
    assert p["rdr229-fkvalidate-chunks-leaf-*"] == pytest.approx(20.0, abs=1.0)
    assert p["rdr229-fkvalidate-chunks-leaf-*:blocked"] == pytest.approx(10.0, abs=1.0)
    assert not any(re.search(r"leaf-\d", n) for n in p), "no per-leaf line"


def test_a_label_with_odd_characters_never_breaks_the_line_shape() -> None:
    def at(w: World, t: float) -> dict | None:
        if t >= 5.0:
            return {"boot_floor": OPEN, "boot_work": []}
        return {"boot_floor": CLOSED, "boot_work": [_move("a b\nc\t: d", "working", 1, 9)]}

    w = World(at)
    w.run(poll_s=1.0)
    assert all(_PHASE_LINE.match(line) or not line.startswith("data-move phase") for _, line in w.lines)
    assert "a b c : d" in _phases(w)


def test_the_first_read_after_our_restart_is_engine_restart_time_and_not_unsplit() -> None:
    # the engine answers at once after the restart; the read that finds it open takes 2 s
    def at(w: World, t: float) -> dict | None:
        if w.restarted_at is None:
            if t < 30.0:
                return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", 1, 9)]}
            return {"boot_floor": CLOSED, "boot_work": [{"id": "rdr229-restart", "what": "restart"}]}
        return {"boot_floor": OPEN, "boot_work": []}

    w = World(at, latency=2.0, restart_s=10.0)
    w.run(poll_s=1.0)
    p = _phases(w)
    assert p["unsplit"] <= 2.1, "only the first read, before the wait had seen anything, is unsplit"
    assert p["engine-restart"] >= 11.9, "the restart and the read that came after it"


def test_the_unattended_run_that_leaves_the_restart_to_the_user_prints_its_split_before_it_says_so() -> None:
    w = World(_split_ladder, restart_s=10.0)
    w.run(with_restart=False, poll_s=1.0)
    texts = [line for _, line in w.lines]
    assert w.restart_calls == 0 and "needs one restart" in texts[-1]
    p = _phases(w)
    assert p["rdr229-stamp-chunks"] == pytest.approx(100.0, abs=1.0) and p["rdr229-swap-chunks"] == pytest.approx(40.0, abs=1.0)
    assert sum(p.values()) == pytest.approx(_total(w), abs=0.2)
    assert max(i for i, x in enumerate(texts) if x.startswith("data-move ")) < len(texts) - 1


def test_a_cause_no_wait_lifts_after_the_wait_engaged_prints_the_split_before_the_skip_line() -> None:
    cause = sorted(wait_mod._UNWAITABLE)[0]

    def at(w: World, t: float) -> dict | None:
        if t < 20.0:
            return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", 1, 9)]}
        return {"boot_floor": {"held": False, "missing": [cause]}, "boot_work": []}

    w = World(at)
    w.run(poll_s=1.0)
    texts = [line for _, line in w.lines]
    assert "does not wait" in texts[-1]
    assert _phases(w)["rdr229-stamp-chunks"] == pytest.approx(20.0, abs=1.0)
    assert _total(w) == pytest.approx(20.0, abs=1.0)
    assert max(i for i, x in enumerate(texts) if x.startswith("data-move ")) < len(texts) - 1


def test_the_opening_line_the_rehearsal_looks_for_is_the_one_the_wait_prints() -> None:
    w = World(_progressing(duration_s=10.0))
    w.run()
    assert any(wait_mod.ENGAGED_OPENING in line for _, line in w.lines)
    assert "RDR-229" in wait_mod.ENGAGED_OPENING


def test_a_wait_that_had_nothing_to_wait_for_prints_no_phase_lines() -> None:
    w = World(lambda w, t: {"boot_floor": OPEN, "boot_work": []})
    w.run()
    assert w.lines == []


def test_a_failed_wait_still_prints_the_split_it_had() -> None:
    def at(w: World, t: float) -> dict | None:
        if t < 20.0:
            return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "working", int(t), 100)]}
        return {"boot_floor": CLOSED, "boot_work": [_move("rdr229-stamp-chunks", "failed")]}

    w = World(at)
    with pytest.raises(DataMoveWaitError):
        w.run(poll_s=1.0)
    assert _phases(w)["rdr229-stamp-chunks"] == pytest.approx(20.0, abs=1.0)
    assert _total(w) == pytest.approx(20.0, abs=1.0)
