# SPDX-License-Identifier: AGPL-3.0-or-later
"""The wait the engine fixtures make for the boot floor (RDR-229 P4.0, nexus-p2m1x.34): a real HTTP server answers ``/v1/status``
as a booting engine does, and the wait returns only once ``boot_floor`` is not held. No tenant and no engine."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests._boot_floor_wait import wait_past_boot_floor
from tests.db._service_fixture import wait_for_service

_HELD = {"status": "ok", "boot_floor": {"held": True, "missing": ["gate3_latch", "name_key_drop_move"]}}
_LIFTED = {"status": "ok", "boot_floor": {"held": False, "missing": []}}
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


def test_the_wait_goes_through_a_503_boot_floor_answer_and_a_held_floor_then_returns_on_ready(engine) -> None:
    e = engine([503, _HELD, 503, _HELD, _LIFTED])
    wait_past_boot_floor("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 5, "it asked until the floor lifted, and no further"


def test_an_engine_that_names_no_floor_is_ready_at_once(engine) -> None:
    e = engine([_NO_FLOOR])
    wait_past_boot_floor("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 1


def test_a_floor_that_never_lifts_times_out_naming_what_it_waits_for() -> None:
    now = [0.0]
    with pytest.raises(TimeoutError, match="gate3_latch"):
        wait_past_boot_floor(
            "h", 1, timeout=5.0, status=lambda h, p: _HELD,
            clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s),
        )
    assert now[0] >= 5.0


def test_wait_for_service_returns_only_once_the_floor_has_lifted(engine) -> None:
    e = engine([503, _HELD, _LIFTED])
    wait_for_service("127.0.0.1", e.port, timeout=30.0)
    assert e.requests == 3
