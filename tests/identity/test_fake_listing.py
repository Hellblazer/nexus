# SPDX-License-Identifier: AGPL-3.0-or-later
"""The identity fakes answer the bindings listing as the engine they stand in for does (nexus-fban1), so a client test
can be run against the current engine and against an older one. The real engine's rule is held by
``IdentityLapseTest`` and by ``row_a_holder_recorded_gone_leaves_the_host_listing...`` in ``test_sweep.py``."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import HOST, FakeClient

#: (id, pid, state, gone_at): only the last is a lapsed holder recorded gone. A live row with a ``gone_at`` cannot be
#: made by the engine, and is here to show the filter reads both fields.
_ROWS = [("i1", 10, "live", None), ("i2", 11, "lapsed", None), ("i3", 12, "live", "2026-12-24T00:00:00Z"),
         ("i4", 13, "lapsed", "2026-12-24T00:00:00Z")]


def _holder(pid: int) -> dict[str, Any]:
    return {"host": HOST, "pid": pid, "started_at": pid * 1000, "proc_start": None, "session_id": f"sid-{pid}"}


def _engine(**kwargs: Any) -> FakeEngine:
    engine = FakeEngine(**kwargs)
    for _, pid, state, gone_at in _ROWS:
        engine.stage(kind="ephemeral", state=state, generation=1, holder=_holder(pid), gone_at=gone_at)
    return engine


def _client(**kwargs: Any) -> FakeClient:
    return FakeClient(bindings=[{"id": i, "state": state, "gone_at": gone_at, "holder": _holder(pid)}
                                for i, pid, state, gone_at in _ROWS], **kwargs)


@pytest.mark.parametrize("make", [_engine, _client], ids=["FakeEngine", "FakeClient"])
@pytest.mark.parametrize("older", [False, True], ids=["current engine", "older engine"])
def test_the_host_listing_leaves_out_recorded_gone_holders_only_on_a_current_engine(
    make: Callable[..., Any], older: bool,
) -> None:
    fake = make(lists_recorded_gone=True) if older else make()

    def ids(**kwargs: Any) -> list[str]:
        return [v["id"] for v in fake.bindings_by_host(HOST, **kwargs)]

    everything = ["i1", "i2", "i3", "i4"]
    assert ids() == (everything if older else ["i1", "i2", "i3"])
    assert ids(include_gone=True) == everything
    assert ids(pid=13) == ["i4"], "a lookup by pid returns it on both"
