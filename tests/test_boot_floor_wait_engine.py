# SPDX-License-Identifier: AGPL-3.0-or-later
"""The boot-floor wait read against a real engine (RDR-229 P4.0, nexus-p2m1x.34).

``tests/test_boot_floor_wait.py`` drives the wait with scripted ``/v1/status`` bodies, and those can only be as right as the reading
of ``held`` they were written from: the first version read ``held: true`` as "refusing", its fakes said the same, and on chas lab-l
(twelve engines booting at once) a test's first catalog request met a 503 ``boot_floor`` 0.5 s after the fixture's wait had returned.
Here the session engine says what ``held`` means. Once ``ensure_engine()`` has returned, the engine must report a floor that holds,
the wait must return at its first answer, and a collection route must not answer 503 ``boot_floor``.

Under the old reading this fails both ways the timing can fall: an engine still refusing reports ``held: false``, which the assertion
on the status body catches; an engine already serving reports ``held: true``, which the old wait took for "refusing" and waited on
until its budget ran out.

No tenant is minted: the boot bearer is the engine's root token, which passes ``AuthFilter`` and so reaches ``BootFloorFilter``.
"""
from __future__ import annotations

import time

import httpx

from tests._boot_floor_wait import wait_past_boot_floor
from tests._engine_substrate import ensure_engine


def test_a_booted_session_engine_serves_collection_routes_and_its_status_says_the_floor_holds() -> None:
    state = ensure_engine()
    port = state["svc_port"]

    started = time.monotonic()
    wait_past_boot_floor("127.0.0.1", port, timeout=30.0)
    assert time.monotonic() - started < 5.0, "the floor holds once ensure_engine() has returned, so the wait returns at its first answer"

    status = httpx.get(f"{state['base_url']}/v1/status", timeout=10.0).json()
    assert status.get("boot_floor") == {"held": True, "missing": []}, (
        f"held is the engine's word for 'collection routes serve'; ensure_engine() returned with {status.get('boot_floor')!r}"
    )

    resp = httpx.get(
        f"{state['base_url']}/v1/catalog/collections/get",
        params={"name": "boot-floor-probe"},
        headers={"Authorization": f"Bearer {state['bearer']}"},
        timeout=30.0,
    )
    assert resp.status_code != 503, f"a collection route refused after the fixture's wait: {resp.status_code} {resp.text[:300]}"
