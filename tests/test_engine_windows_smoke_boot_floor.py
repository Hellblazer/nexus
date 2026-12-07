# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Windows engine smoke waits for RDR-229's boot floor before its first collection-scoped call (nexus-p2m1x.35).

A fresh engine answers ``/health`` and serves migration-only until gate 3 latches and the name-key drop move completes;
``POST /v1/vectors/embed`` is collection-scoped, so the floor refuses it with a typed 503 (``reason: boot_floor``) in that
window. The smoke fired the embed at once and went red on develop 838ac9c9d2 (job 146400382930). It now polls
``GET /v1/status`` until ``boot_floor.held``, bounded, and fails naming the floor when it never lifts. The fakes are the
ones ``tests/test_engine_windows_smoke.py`` drives ``run()`` with (that file is at its size cap).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import engine_windows_smoke as es
from tests.test_engine_windows_smoke import (
    GOOD_EMBED,
    GOOD_VERSION,
    FakeHttp,
    FakeLauncher,
    _ListingRunner,
    _run,
)

_COMPLETION = {"gate1": {"state": "open"}}


def _status(held: bool, missing: list[str]) -> str:
    return json.dumps({"rdr229_completion": _COMPLETION, "boot_floor": {"held": held, "missing": missing}})


class FloorHttp(FakeHttp):
    """An engine whose floor is closed for the first *closed_polls* reads of ``/v1/status`` and then lifts. The embed is
    refused 503 ``boot_floor`` while the floor is closed, the real engine's shape."""

    def __init__(self, *, closed_polls: int, missing: tuple[str, ...] = ("gate3_latch", "name_key_drop_move")) -> None:
        super().__init__(version=GOOD_VERSION, embed=GOOD_EMBED)
        self.closed_polls = closed_polls
        self.missing = list(missing)
        self.status_reads = 0

    def _held(self) -> bool:
        return self.status_reads > self.closed_polls

    def get(self, url: str, headers: dict[str, str]) -> tuple[int, str]:
        if url.endswith("/v1/status"):
            self.calls.append(("GET", url))
            self.status_reads += 1
            return 200, _status(True, []) if self._held() else _status(False, self.missing)
        return super().get(url, headers)

    def post_json(self, url: str, headers: dict[str, str], payload: dict) -> tuple[int, str]:
        if url.endswith("/v1/vectors/embed") and not self._held():
            self.calls.append(("POST", url))
            body = {"error": "the engine is serving migration-only", "reason": "boot_floor", "missing": self.missing}
            return 503, json.dumps(body)
        return super().post_json(url, headers, payload)


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "non-windows"])
def test_a_floor_that_lifts_after_a_few_polls_passes_and_the_embed_waits_for_it(tmp_path: Path, windows: bool) -> None:
    http = FloorHttp(closed_polls=4)
    launcher = FakeLauncher()
    out, _, http, _ = _run(tmp_path, windows=windows, http=http, launcher=launcher, runner=_ListingRunner(launcher))
    assert out[-1] == "SMOKE PASSED"
    kinds = [(m, u.rsplit("/", 1)[-1]) for m, u in http.calls]
    embed_at = kinds.index(("POST", "embed"))
    # five status reads (four closed, one held) and only then the embed, which is never refused
    assert kinds[:embed_at] == [("GET", "health"), ("GET", "version")] + [("GET", "status")] * 5
    assert kinds.count(("POST", "embed")) == 1
    assert any(line.startswith("SMOKE boot floor: held after ") for line in out), out


def test_a_floor_that_never_lifts_fails_naming_boot_floor_and_what_it_waits_for(tmp_path: Path) -> None:
    http = FloorHttp(closed_polls=10**9)
    with pytest.raises(es.SmokeError, match=r"boot floor did not lift within 3s.*gate3_latch.*name_key_drop_move") as err:
        _run(tmp_path, windows=True, http=http, boot_floor_timeout_s=3)
    assert "log tail" in str(err.value)
    assert not any(u.endswith("/v1/vectors/embed") for _, u in http.calls), "the embed must not run under a closed floor"
    assert [u for _, u in http.calls if u.endswith("/v1/status")] == ["http://127.0.0.1:55002/v1/status"] * 4


@pytest.mark.parametrize("text", ["{}", '{"boot_floor":null}', '{"boot_floor":{"held":"true"}}', "not json", "[1]"])
def test_a_status_without_a_held_floor_is_not_taken_as_lifted(text: str) -> None:
    assert es.boot_floor_block(text) is None or es.boot_floor_block(text).get("held") is not True


def test_the_floor_block_is_read_from_the_status() -> None:
    assert es.boot_floor_block(_status(True, [])) == {"held": True, "missing": []}
    assert es.boot_floor_block(_status(False, ["gate3_latch"])) == {"held": False, "missing": ["gate3_latch"]}


def test_the_default_floor_wait_is_the_gates_240s() -> None:
    assert es.BOOT_FLOOR_WAIT_S == 240
