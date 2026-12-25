# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-lyfv5: ``HttpTokenStore`` must not send a mutating POST again when the reply was lost.

A reset after the request left (``ReadError``, ``RemoteProtocolError``) does not say whether the engine applied
it. Sending it again can delete a session token minted in between, bring a closed session back, or answer
``revoked: false`` for a revoke that happened. A refused connection (``ConnectError``) reached no engine and is
still resent (tests/db/test_om64x_stale_port_recovery.py).

Real engine: the request reaches it and is applied; only the reply is dropped, and the lease then names the
same engine as a new endpoint, as after a supervisor restart.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from nexus.db import service_endpoint
from nexus.db.t2.http_token_store import HttpTokenStore


def _drop_reply(
    patch: pytest.MonkeyPatch, store: HttpTokenStore, *, meanwhile: Callable[[], object] = lambda: None,
) -> None:
    """*store*'s next POST reaches the engine, which applies it; *meanwhile* runs; the reply is then lost."""
    endpoint = (store._base_url, store._auth_token)  # noqa: SLF001
    send = store._client.post  # noqa: SLF001

    def post(path: str, json: Any = None) -> httpx.Response:
        send(path, json=json).raise_for_status()
        meanwhile()
        raise httpx.ReadError("the reply was lost")

    patch.setattr(store._client, "post", post)  # noqa: SLF001
    patch.setattr(service_endpoint, "recover_endpoint_from_lease", lambda current, **kw: endpoint)


def _outcome(call: Callable[[], object]) -> object:
    """What the caller got: the returned value, or the name of the error."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 — the comparison names the type
        return type(exc).__name__


def test_a_mutating_post_is_not_resent_after_a_lost_reply_and_a_read_is(t2_service_env: str) -> None:
    """One journey, compared as one value so a failure shows every leg at once."""
    tenant = t2_service_env
    url, token = os.environ["NX_SERVICE_URL"], os.environ["NX_SERVICE_TOKEN"]
    seen: dict[str, object] = {}
    with (
        HttpTokenStore(base_url=url, tenant=tenant, _token=token) as store,
        HttpTokenStore(base_url=url, tenant=tenant, _token=token) as other,
    ):
        other.start_session("replay-close")
        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store, meanwhile=lambda: other.start_session("replay-close"))
            seen["close: caller got"] = _outcome(lambda: store.close_session("replay-close"))
        seen["close: the token minted in between was still there"] = other.close_session("replay-close")["closed"]

        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store, meanwhile=lambda: other.close_session("replay-start"))
            seen["start: caller got"] = _outcome(lambda: type(store.start_session("replay-start")).__name__)
        seen["start: the closed session came back"] = other.close_session("replay-start")["closed"]

        issued = other.issue_token(tenant, label="replay-revoke")
        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store)
            seen["revoke: caller got"] = _outcome(lambda: store.revoke_token(issued["token_hash"]))
        row = next(r for r in other.list_tokens(tenant) if r["token_hash"] == issued["token_hash"])
        seen["revoke: the engine had applied it"] = row["revoked_at"] is not None

        with pytest.MonkeyPatch.context() as patch:
            _drop_reply(patch, store)
            rows = _outcome(lambda: store.list_tokens(tenant))
        seen["read: resent and answered"] = isinstance(rows, list) and bool(rows)

    assert seen == {
        "close: caller got": "ReadError",
        "close: the token minted in between was still there": 1,
        "start: caller got": "ReadError",
        "start: the closed session came back": 0,
        "revoke: caller got": "ReadError",
        "revoke: the engine had applied it": True,
        "read: resent and answered": True,
    }
