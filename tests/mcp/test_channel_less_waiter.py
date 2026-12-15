# SPDX-License-Identifier: AGPL-3.0-or-later
"""A session launched without the conexus channel holds one parked wait, not two.

`nx tuple wait` (RDR-233) is the channel-less session's push path for its mailbox and board topics, so the
ChannelWaiter's own mailbox and board wait would be a second long-poll over the same rows, with notices that
go nowhere. With the launch flag read as False the waiter parks only on the topics an aura holds (RDR-249), which
only the waiter feeds, and it announces nothing. A True or None read is today's behaviour unchanged.

Every test asserts what reaches the wire: the `wait` and `rd` calls the store saw and the notices the sender saw.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nexus.mcp import channel
from nexus.mcp.subscriptions import SubscriptionSet
from tests.test_mcp_channel import _FakeSender, _FakeTupleStore, _fake_store_factory, _subs

BOARD = "board/ci/x--done"
OTHER_BOARD = "board/release-notes"


def _waiter(
    subs: SubscriptionSet, fake: _FakeTupleStore, sender: _FakeSender, probe_value: bool | None,
    *, state_dir: Path | None = None, wait_timeout_s: int = 0,
) -> channel.ChannelWaiter:
    return channel.ChannelWaiter(
        subs.session_id, _fake_store_factory(fake), subs, sender=sender, state_dir=state_dir,
        channel_flag_probe=lambda: probe_value, engine_version_probe=lambda: None,
        wait_timeout_s=wait_timeout_s,  # 0: an idle tick returns at once instead of parking for a real interval
        min_tick_interval_s=0.0, board_coalesce_s=0.0,
    )


async def _run_one_tick(waiter: channel.ChannelWaiter, *, during: list | None = None) -> None:
    """`run()` through its start-up and exactly one tick, with no timed loop.

    *during* collects the on-disk status record as the tick begins, which is `run()`'s alive window."""
    real_tick = waiter.tick

    async def one_tick() -> None:
        if during is not None and waiter.state_dir is not None:
            during.append(channel.read_channel_status(waiter.state_dir, waiter.session_id))
        waiter._stopped = True  # noqa: SLF001 -- end the loop after this tick
        await real_tick()

    waiter.tick = one_tick  # type: ignore[method-assign]
    await waiter.run()


def _seeded_session() -> tuple[SubscriptionSet, _FakeTupleStore]:
    """A bound mailbox and a session board topic, each holding an unread row."""
    sid = str(uuid.uuid4())
    subs = _subs(sid)
    subs.subscribe(OTHER_BOARD, templates=[])
    fake = _FakeTupleStore()
    fake.seed(f"mailbox/{sid}", "m1", "hello")
    fake.seed(OTHER_BOARD, "p1", "post")
    return subs, fake


@pytest.mark.asyncio
async def test_a_channel_less_session_with_no_aura_sends_no_wait_and_no_read(tmp_path: Path) -> None:
    subs, fake = _seeded_session()
    sender, seen = _FakeSender(), []
    waiter = _waiter(subs, fake, sender, False, state_dir=tmp_path)
    waiter.aura_sink = lambda topic, rows: seen.append(topic)
    during: list = []

    await _run_one_tick(waiter, during=during)

    assert fake.wait_calls == []
    assert fake.rd_calls == []
    assert sender.calls == []
    assert seen == []
    assert len(during) == 1 and during[0]["alive"] is True and during[0]["channel_flag"] is False


@pytest.mark.asyncio
async def test_a_channel_less_session_waits_only_on_the_aura_topic_and_announces_nothing() -> None:
    subs, fake = _seeded_session()
    subs.subscribe_aura("ci-red", BOARD)
    fake.seed(BOARD, "a1", "red", dims={"kind": "ci-done"})
    sender, seen = _FakeSender(), []
    waiter = _waiter(subs, fake, sender, False)
    waiter.aura_sink = lambda topic, rows: seen.append((topic, [r.id for r in rows]))

    await _run_one_tick(waiter)

    assert len(fake.wait_calls) == 1
    specs, _timeout = fake.wait_calls[0]
    assert [s.subspace for s in specs] == [BOARD]
    assert specs[0].announce is not None and specs[0].announce.subscriber == subs.session_id
    assert fake.rd_calls == []
    assert seen == [(BOARD, ["a1"])]
    assert sender.calls == []


@pytest.mark.asyncio
async def test_a_channel_less_session_that_also_subscribes_the_aura_topic_still_announces_nothing() -> None:
    subs, fake = _seeded_session()
    subs.subscribe_aura("ci-red", BOARD)
    subs.subscribe(BOARD, templates=[])
    fake.seed(BOARD, "a1", "red", dims={"kind": "ci-done"})
    sender, seen = _FakeSender(), []
    waiter = _waiter(subs, fake, sender, False)
    waiter.aura_sink = lambda topic, rows: seen.append((topic, [r.id for r in rows]))

    await _run_one_tick(waiter)

    specs, _timeout = fake.wait_calls[0]
    assert [s.subspace for s in specs] == [BOARD]
    assert seen == [(BOARD, ["a1"])]
    assert sender.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_value", [True, None])
async def test_a_channel_or_unknown_launch_keeps_the_mailbox_and_board_specs(probe_value: bool | None) -> None:
    subs, fake = _seeded_session()
    subs.subscribe_aura("ci-red", BOARD)
    sender = _FakeSender()
    waiter = _waiter(subs, fake, sender, probe_value)

    await _run_one_tick(waiter)

    assert len(fake.wait_calls) == 1
    specs, _timeout = fake.wait_calls[0]
    assert [s.subspace for s in specs] == [f"mailbox/{subs.session_id}", OTHER_BOARD, BOARD]
    mailbox_spec, board_spec = specs[0], specs[1]
    assert mailbox_spec.announce is not None and mailbox_spec.announce.subscriber is None
    assert board_spec.announce is not None and board_spec.announce.subscriber == subs.session_id
    # the start-up catch-up read of the mailbox is today's behaviour too
    assert [call[0] for call in fake.rd_calls] == [f"mailbox/{subs.session_id}"]
    # and the rows are announced as before
    assert {m["subspace"] for _c, m in sender.calls} == {f"mailbox/{subs.session_id}", OTHER_BOARD}


@pytest.mark.asyncio
async def test_an_aura_hold_on_a_topic_the_session_subscribes_enters_a_channel_less_waiters_specs() -> None:
    subs, fake = _seeded_session()
    subs.subscribe(BOARD, templates=[])
    waiter = _waiter(subs, fake, _FakeSender(), False)
    waiter._channel_flag = False  # noqa: SLF001 -- what `run()` reads at start-up
    assert waiter._build_specs() == []  # noqa: SLF001 -- no aura yet: the waiter has nothing to park on

    subs.subscribe_aura("ci-red", BOARD)

    assert [s.subspace for s in waiter._build_specs()] == [BOARD]  # noqa: SLF001


class _ParkSignalEvent(asyncio.Event):
    """The waiter's `_subs_changed`, announcing when an idle tick has reached its park."""

    def __init__(self, parked: asyncio.Event) -> None:
        super().__init__()
        self._parked = parked

    async def wait(self) -> bool:
        self._parked.set()  # no suspension between this and the park below, so a later `set()` cannot be missed
        return await super().wait()


@pytest.mark.asyncio
async def test_an_idle_channel_less_waiter_is_woken_by_an_aura_hold_on_a_topic_the_session_subscribes() -> None:
    subs, fake = _seeded_session()
    subs.subscribe(BOARD, templates=[])
    # A park this long never ends inside the test: only the subscription change can end the idle tick.
    waiter = _waiter(subs, fake, _FakeSender(), False, wait_timeout_s=60)
    loop = asyncio.get_running_loop()
    parked, waited = asyncio.Event(), asyncio.Event()
    waiter._subs_changed = _ParkSignalEvent(parked)  # noqa: SLF001 -- the seam the idle tick parks on
    real_wait = fake.wait

    def wait_then_stop(specs, timeout_s):  # runs on a worker thread (`asyncio.to_thread`)
        try:
            return real_wait(specs, timeout_s)
        finally:
            waiter._stopped = True  # noqa: SLF001 -- one wait is all this test needs; end the loop after it
            loop.call_soon_threadsafe(waited.set)

    fake.wait = wait_then_stop  # type: ignore[method-assign]
    task = asyncio.create_task(waiter.run())
    try:
        # The timeouts only guard a hang: each event is set by the code under test, not by the clock.
        await asyncio.wait_for(parked.wait(), 30)
        assert fake.wait_calls == []

        subs.subscribe_aura("ci-red", BOARD)

        await asyncio.wait_for(waited.wait(), 30)
        assert len(fake.wait_calls) == 1
        assert [s.subspace for s in fake.wait_calls[0][0]] == [BOARD]
    finally:
        waiter._stopped = True  # noqa: SLF001
        waiter._subs_changed.set()  # noqa: SLF001 -- release a park left behind by a failed assertion
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_value", [False, True, None])
async def test_a_topic_the_session_subscribed_before_an_aura_held_it_starts_where_the_waiter_can_replay_from(
    probe_value: bool | None,
) -> None:
    """A channel-less waiter never parked the session's topic, so nothing is stamped there: the aura's spec starts
    at the aura's own hold time. A channel waiter has been stamping since the session subscribed: it keeps the min."""
    sid = str(uuid.uuid4())
    started = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    subs = SubscriptionSet.from_json({"session_id": sid, "board": [BOARD], "board_since": {BOARD: started}})
    subs.identity = sid
    held_at = datetime.now(UTC)
    subs.subscribe_aura("ci-red", BOARD)
    fake = _FakeTupleStore()
    waiter = _waiter(subs, fake, _FakeSender(), probe_value)

    await _run_one_tick(waiter)

    spec = next(s for s in fake.wait_calls[0][0] if s.subspace == BOARD)
    assert spec.since is not None
    skew = timedelta(seconds=waiter.board_start_skew_s)
    sent = datetime.fromisoformat(spec.since[0]) + skew
    if probe_value is False:
        assert sent >= held_at
    else:
        assert sent == datetime.fromisoformat(started)
