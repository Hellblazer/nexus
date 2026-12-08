# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wait until a test engine is past the boot floor (RDR-229 P4.0, nexus-p2m1x.34).

The engine binds its port before gate 3 has latched, and until it has every collection route answers 503 ``boot_floor``
(a fresh install lifts the floor within seconds of the bind, longer on a loaded host). A fixture that waits for the TCP
connect alone hands its tests an engine that may still refuse them, so the first request of a test races the floor. The
unauthenticated ``GET /v1/status`` carries ``boot_floor`` (``{"held": bool, "missing": [...]}``; absent on an engine with no
floor), and this waits on it.

``held`` is the engine's word for "every condition holds: collection routes serve" (``BootFloor.State``; ``BootFloorFilter`` refuses
while it is false, and ``nx doctor`` reads it the same way). A refusing engine says ``held: false`` and names what it waits for, so the
wait returns on ``held: true`` and never on ``false``. It once read the field the other way round and returned at the first answer of
a refusing engine (the chas lab-l 503 of 2026-12-05).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable

#: How long a fixture waits for the floor to hold once the engine is up. Under pool load the floor has lifted 64 s after the ready
#: line (chas lab-l, twelve engines booting at once), so a minute is too short; this is the engine boot's own ceiling
#: (``tests._engine_substrate._ENGINE_CEILING_S``).
BOOT_FLOOR_BUDGET_S: float = 300.0


def _status_body(host: str, port: int) -> dict | None:
    """The decoded ``/v1/status`` body, or None when the engine does not answer 200 with a JSON object (a 503, a reset)."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/v1/status", timeout=2.0) as resp:  # noqa: S310 — loopback test engine
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def wait_past_boot_floor(
    host: str,
    port: int,
    *,
    timeout: float = BOOT_FLOOR_BUDGET_S,
    status: Callable[[str, int], dict | None] = _status_body,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Return once ``/v1/status`` says the floor holds (or names no floor); raise ``TimeoutError`` naming what it waits for.

    An answer that is not a 200 with a JSON body (the engine still binding, a 503) is not ready and is asked again. *status*,
    *clock* and *sleep* are injectable so a test drives the wait without real time."""
    deadline = clock() + timeout
    last: object = None
    while True:
        body = status(host, port)
        if body is not None:
            floor = body.get("boot_floor")
            if not isinstance(floor, dict) or floor.get("held") is True:
                return
            last = floor.get("missing")
        if clock() >= deadline:
            raise TimeoutError(
                f"the engine on {host}:{port} is still behind the boot floor after {timeout:g}s (waiting for: {last})"
            )
        sleep(0.1)
