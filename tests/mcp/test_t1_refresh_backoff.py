# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-lyfv5: a failed T1 session-token refresh is tried again soon, not half a TTL later.

A mint the engine applied but never answered has already replaced the old token, so waiting out the ordinary
interval leaves the lease naming a dead one. Time is faked: the loop's sleeps are recorded, not waited.
"""
from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from nexus.db.t2 import http_token_store
from nexus.mcp import core
from tests._module_seam import setattr_in


def _sleeps(
    monkeypatch: pytest.MonkeyPatch, outcomes: Sequence[bool], interval: float,
) -> list[float]:
    """Run the refresh loop through *outcomes* (True: the mint answers) and return every delay it slept."""
    remaining = list(outcomes)
    delays: list[float] = []

    class _Store:
        def __init__(self, **kw: object) -> None:
            pass

        def __enter__(self) -> _Store:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def start_session(self, session_id: str) -> dict:
            if not remaining.pop(0):
                raise RuntimeError("mint failed")
            return {"session_token": f"token-{len(remaining)}", "expires_in_seconds": interval * 2}

    async def _sleep(delay: float, *args: object, **kw: object) -> None:
        delays.append(delay)
        if not remaining:
            raise asyncio.CancelledError

    monkeypatch.setattr(http_token_store, "HttpTokenStore", _Store)
    setattr_in(monkeypatch, "nexus.mcp.t1_refresh", "asyncio.sleep", _sleep)
    monkeypatch.setenv("NX_T1_SESSION", "the-first-token")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(core._t1_session_refresh_loop("refresh-backoff", interval))  # noqa: SLF001
    return delays


def test_a_failed_refresh_backs_off_from_thirty_seconds_and_a_success_resets_it(monkeypatch) -> None:
    delays = _sleeps(monkeypatch, [False, False, False, True, False, True], interval=43_200.0)

    assert delays == [43_200.0, 30.0, 60.0, 120.0, 43_200.0, 30.0, 43_200.0]


def test_the_retry_delay_is_capped(monkeypatch) -> None:
    delays = _sleeps(monkeypatch, [False] * 40, interval=43_200.0)

    assert delays[1:7] == [30.0, 60.0, 120.0, 240.0, 480.0, 900.0]
    assert set(delays[7:]) == {900.0}


def test_the_retry_delay_never_exceeds_the_ordinary_interval(monkeypatch) -> None:
    delays = _sleeps(monkeypatch, [False, False, False], interval=45.0)

    assert delays == [45.0, 30.0, 45.0, 45.0]
