# SPDX-License-Identifier: AGPL-3.0-or-later
"""A session launched without the conexus channel holds one parked wait, not two.

`nx tuple wait` (RDR-233) is the channel-less session's push path for its mailbox and board topics, so the
ChannelWaiter's own mailbox and board wait would be a second long-poll over the same rows, with notices that
go nowhere. With the launch flag read as False the waiter parks only on the topics an aura holds (RDR-249), which
only the waiter feeds, and it announces nothing. A True or None read is today's behaviour unchanged.

Every test asserts what reaches the wire: the `wait` and `rd` calls the store saw and the notices the sender saw.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from nexus.mcp import channel
from nexus.mcp.subscriptions import SubscriptionSet
from tests.test_mcp_channel import _FakeSender, _FakeTupleStore, _fake_store_factory, _subs

BOARD = "board/ci/x--done"
OTHER_BOARD = "board/release-notes"


def _waiter(
    subs: SubscriptionSet, fake: _FakeTupleStore, sender: _FakeSender, probe_value: bool | None,
    *, state_dir: Path | None = None,
) -> channel.ChannelWaiter:
    return channel.ChannelWaiter(
        subs.session_id, _fake_store_factory(fake), subs, sender=sender, state_dir=state_dir,
        channel_flag_probe=lambda: probe_value, engine_version_probe=lambda: None,
        wait_timeout_s=0,  # an idle tick returns at once instead of parking for a real interval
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
