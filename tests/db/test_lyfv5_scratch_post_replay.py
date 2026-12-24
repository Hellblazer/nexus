# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-lyfv5: ``HttpScratchStore`` must not send a write again when the reply was lost.

Resending a ``put`` brings back an entry deleted in between (or answers 409 for a write that landed); resending
``session/close`` deletes what another writer put in between.

Real engine: the request reaches it and is applied; only the reply is dropped.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from nexus.db.http_scratch_store import HttpScratchStore


def _drop_reply(
    patch: pytest.MonkeyPatch, store: HttpScratchStore, *, meanwhile: Callable[[], object] = lambda: None,
) -> None:
    """*store*'s next send reaches the engine, which applies it; *meanwhile* runs; the reply is then lost."""
    send = store._send  # noqa: SLF001
    dropped: list[str] = []

    def lossy(path: str, *, json: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        resp = send(path, json=json, headers=headers)
        if not dropped:
            dropped.append(path)
            resp.raise_for_status()
            meanwhile()
            raise httpx.ReadError("the reply was lost")
        return resp

    patch.setattr(store, "_send", lossy)
    patch.setattr(store, "_rebind_from_lease", lambda: True)


def _outcome(call: Callable[[], object]) -> str:
    """``answered``, or what the raised error says about the write."""
    try:
        call()
    except RuntimeError as exc:
        return "outcome unknown" if "outcome unknown" in str(exc) else str(exc)
    return "answered"


def _contents(store: HttpScratchStore) -> list[str]:
    return sorted(e["content"] for e in store.list_entries())


def test_a_scratch_write_is_not_resent_after_a_lost_reply_and_a_read_is(t2_service_env: str) -> None:
    """One journey, compared as one value so a failure shows every leg at once."""
    store, other = HttpScratchStore(), HttpScratchStore()
    seen: dict[str, object] = {}
    try:
        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store, meanwhile=lambda: [other.delete(e["id"]) for e in other.list_entries()])
            seen["put: caller got"] = _outcome(lambda: store.put("deleted in between"))
        seen["put: entries afterwards"] = _contents(other)

        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store, meanwhile=lambda: other.put("written after the close"))
            seen["close: caller got"] = _outcome(store.close_session)
        seen["close: entries afterwards"] = _contents(other)

        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store)
            seen["read: resent and answered"] = _outcome(store.list_entries)
    finally:
        other.close_session()

    assert seen == {
        "put: caller got": "outcome unknown",
        "put: entries afterwards": [],
        "close: caller got": "outcome unknown",
        "close: entries afterwards": ["written after the close"],
        "read: resent and answered": "answered",
    }
