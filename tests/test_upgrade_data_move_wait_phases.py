# SPDX-License-Identifier: AGPL-3.0-or-later
"""The data-move wait's own phase split (nexus-zzbtl, 6e A2): the phases ``nx upgrade`` prints from what each poll of
``/v1/status`` showed. The world, clock and status fakes are the ones in ``test_upgrade_data_move_wait``.
"""

from __future__ import annotations

import re
import time

import pytest

from nexus import upgrade_data_move_wait as wait_mod
from nexus.upgrade_data_move_wait import DataMoveWaitError
from tests.test_upgrade_data_move_wait import CLOSED, OPEN, World, _move, _progressing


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
