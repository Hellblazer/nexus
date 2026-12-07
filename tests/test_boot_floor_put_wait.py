# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35 (fix round 1): how long a note put sits in the engine's boot floor before it answers.

Every client retries a ``boot_floor`` 503 on its own for BOOT_FLOOR_WAIT_S (60 s); a put makes several refused calls in a row
(the collection listing, the collection pre-registration, the catalog registration, the catalog-hook failure record), and each
one waits its own window. This drives ``put_note`` through the real vector, catalog and T2 clients with every transport call
refused with the floor's 503 and the sleeps recorded on a fake clock, and counts the windows. The count is measured, not designed:
the test pins what it is today so a change to it is seen (the retry timing itself is not under test, and is unchanged).

Round 1 measured four windows (the listing, the collection lookup, the catalog registration and the hook-failure record, which round 2 no longer writes for a floor). Round 2
(``gateway_backoff``'s boot-floor flag) makes it one: the first call that exhausts a floor retry marks the process, and each later
call reads ``/v1/status`` once and, with ``held`` false, stops without a window of its own.
"""
from __future__ import annotations

import io
import urllib.error

import httpx
import pytest

import nexus.catalog.note_write as nw
import nexus.db.gateway_backoff as gb
import nexus.db.http_vector_client as hv
from nexus.db.gateway_backoff import BOOT_FLOOR_WAIT_S
from nexus.db.service_endpoint import resolve_service_endpoint
from nexus.db.t2 import _refreshable_client as mod
from tests._module_seam import module_time

pytestmark = pytest.mark.usefixtures("t2_service_env")

_COLLECTION = "knowledge__boot-floor-wait__bge-base-en-v15-768__v1"
_BODY = b'{"error":"the engine is serving migration-only","reason":"boot_floor","missing":["gate3_latch","name_key_drop_move"]}'

def test_a_put_under_the_floor_waits_this_many_windows(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    calls: list[str] = []
    module_time(monkeypatch, hv).sleep = sleeps.append
    module_time(monkeypatch, mod).sleep = sleeps.append

    def vector_refused(method, path, **_k):
        calls.append(f"vector {method} {path}")
        raise urllib.error.HTTPError(
            url="http://svc" + path, code=503, msg="err", hdrs={"Retry-After": "5"}, fp=io.BytesIO(_BODY))

    def t2_refused(self, method, path, *_a, **_k):
        calls.append(f"t2/catalog {method} {path}")
        request = httpx.Request(method, "http://svc" + path)
        raise httpx.HTTPStatusError(
            "503", request=request, response=httpx.Response(503, headers={"Retry-After": "5"}, content=_BODY, request=request))

    # The real vector client stashes the endpoint of each attempt; the faked transport does not, so say what it would (the T2 clients' URL).
    monkeypatch.setattr(hv, "_attempt_url", lambda: resolve_service_endpoint()[0])
    monkeypatch.setattr(hv, "_request_once", vector_refused)
    monkeypatch.setattr(mod.RefreshableHttpStoreMixin, "_request_once", t2_refused)
    monkeypatch.setattr("nexus.db.serving_engine_version.require_note_uri_engine", lambda: None)
    status_reads: list[int] = []
    monkeypatch.setattr(gb, "_fetch_engine_status", lambda: status_reads.append(1) or {"boot_floor": {"held": False, "missing": ["name_key_drop_move"]}})
    gb.reset_boot_floor_seen()

    out = nw.put_note(content="a note put under the floor", collection=_COLLECTION, title="floor-wait")

    windows = sum(sleeps) / BOOT_FLOOR_WAIT_S
    refused = list(dict.fromkeys(calls))
    assert out.status == nw.NO_CATALOG and out.boot_floor is not None, "the put ended at the floor"
    # Round 1 measured four refused calls, each waiting a full window (four minutes). With the floor flag only the first waits: the
    # later ones read status once, see held=false and stop. Measured on the fix-round-2 tree.
    first = "vector GET /v1/vectors/stats?fields=routing"
    assert refused[0] == first and set(refused) <= {
        first,
        "t2/catalog GET /v1/catalog/collections/get",
        "t2/catalog POST /v1/catalog/manifest/docs_for_chashes",
    }, refused
    assert not any("hook_failures" in c for c in calls), "the floor is not a hook defect: nothing is recorded, and the record is a refused route"
    assert calls.count(first) == 13, "the first call asked through its whole window"
    assert all(calls.count(c) == 1 for c in refused[1:]), f"each later call is asked once and stops: {calls}"
    assert windows <= 1.1, f"at most one 60 s window across every call a put makes: {windows}"
    assert len(status_reads) == len(refused) - 1, "one status read per later call"
    gb.reset_boot_floor_seen()
