# SPDX-License-Identifier: AGPL-3.0-or-later
"""The wait the engine fixtures make for the boot floor (RDR-229 P4.0, nexus-p2m1x.34): a real HTTP server answers ``/v1/status``
as a booting engine does, and the wait returns only once ``boot_floor`` says the floor holds. No tenant and no engine.

``held`` is the engine's word for "every condition holds, collection routes serve" (``BootFloor.State``): a refusing engine says
``held: false`` and names what it waits for, a serving one ``held: true`` with nothing missing. The scripted bodies below are those
three shapes as ``CompletionBootWork.bootFloor()`` and ``BootFloor.State.UNREAD`` build them; the wait once read ``held`` the other way
round, returned at the first answer of a refusing engine, and its fakes agreed with it (the chas lab-l 503 of 2026-12-05).
``tests/test_boot_floor_wait_engine.py`` holds the same reading against a real engine."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests._boot_floor_wait import BOOT_FLOOR_BUDGET_S, wait_past_boot_floor
from tests.db._service_fixture import wait_for_service

#: No completion check has sampled yet (``BootFloor.State.UNREAD``): refusing.
_UNREAD = {"status": "ok", "boot_floor": {"held": False, "missing": ["readiness_unreadable"]}}
#: Sampled, and gate 3 and the name-key drop move are still outstanding: refusing (the chas lab-l failure's body).
_REFUSING = {"status": "ok", "boot_floor": {"held": False, "missing": ["gate3_latch", "name_key_drop_move"]}}
#: Every condition holds (``BootFloor.State.HELD``): collection routes serve.
_SERVING = {"status": "ok", "boot_floor": {"held": True, "missing": []}}
_NO_FLOOR = {"status": "ok"}


class _Engine:
    """Answers ``/v1/status`` from a script, one entry per request (the last one repeats): a dict is a 200 body, an int a bare status."""

    def __init__(self, script: list[object]) -> None:
        self.script = list(script)
        self.requests = 0
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — http.server's name
                step = outer.script[min(outer.requests, len(outer.script) - 1)]
                outer.requests += 1
                if isinstance(step, int):
                    self.send_response(step)
                    body = json.dumps({"error": "the engine is serving migration-only", "reason": "boot_floor"}).encode()
                else:
                    self.send_response(200)
                    body = json.dumps(step).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                return None

        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def engine():
    made: list[_Engine] = []

    def make(script: list[object]) -> _Engine:
        made.append(_Engine(script))
        return made[-1]

    yield make
    for e in made:
        e.close()


def test_the_wait_goes_through_a_503_and_a_refusing_floor_then_returns_once_the_floor_holds(engine) -> None:
    e = engine([503, _UNREAD, 503, _REFUSING, _SERVING])
    wait_past_boot_floor("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 5, "it asked until the floor held, and no further"


def test_a_refusing_floor_is_never_taken_for_ready(engine) -> None:
    e = engine([_REFUSING])
    with pytest.raises(TimeoutError, match="gate3_latch"):
        wait_past_boot_floor("127.0.0.1", e.port, timeout=1.0)
    assert e.requests > 1


def test_an_engine_that_names_no_floor_is_ready_at_once(engine) -> None:
    e = engine([_NO_FLOOR])
    wait_past_boot_floor("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 1


def test_a_serving_engine_is_ready_at_once(engine) -> None:
    e = engine([_SERVING])
    wait_past_boot_floor("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 1


def test_a_floor_that_never_lifts_times_out_naming_what_it_waits_for() -> None:
    now = [0.0]
    with pytest.raises(TimeoutError, match="gate3_latch"):
        wait_past_boot_floor(
            "h", 1, timeout=5.0, status=lambda h, p: _REFUSING,
            clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s),
        )
    assert now[0] >= 5.0


def test_the_default_budget_outlasts_the_floor_seen_under_load() -> None:
    """On chas lab-l with twelve engines booting at once the floor lifted 64 s after the engine was ready; a 60 s budget would have
    turned that race into a failed boot."""
    now = [0.0]
    answers = iter([_REFUSING] * 650 + [_SERVING])
    wait_past_boot_floor(
        "h", 1, status=lambda h, p: next(answers),
        clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s),
    )
    assert 64.0 < now[0] < BOOT_FLOOR_BUDGET_S


def test_wait_for_service_returns_only_once_the_floor_holds(engine) -> None:
    e = engine([503, _REFUSING, _SERVING])
    wait_for_service("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 3
