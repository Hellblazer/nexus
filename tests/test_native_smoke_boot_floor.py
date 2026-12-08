"""native-smoke.sh's boot-floor wait, run for real against a fake engine (nexus-p2m1x.34).

A fresh engine answers /health and serves migration-only until gate 3 latches and the name-key drop move completes,
refusing every collection-scoped route with 503 boot_floor. The Linux native smoke fired taxonomy/chash/catalog at once
after the completion check and got that 503 (run 47876627997), so the script now polls ``GET /v1/status`` until
``boot_floor.held`` before the jOOQ runtime path, bounded by NATIVE_SMOKE_BOOT_FLOOR_WAIT_S (default 240). These tests
drive the script with the stub ``docker`` and short ``sleep`` of ``tests/test_native_smoke_script_paths.py``, whose fake
engine is given ``floor*`` modes here: the fake is that file's ``_BIN`` with the modes spliced in (the sibling file is at
the test-size cap), swapped in for the length of one test. The Windows counterpart is
``tests/test_engine_windows_smoke_boot_floor.py``.
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest

from tests import test_native_smoke_script_paths as paths
from tests._child_process import kill_if_identity
from tests.test_native_smoke_script_paths import _container, _run

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("curl") is None,
    reason="the smoke script is bash and curls the engine",
)

# "floor": /v1/status answers rdr229_completion (so the completion check passes) and a boot_floor block that is closed for
# the first FAKE_FLOOR_CLOSED status reads (the completion check's is the first) and held after; FAKE_FLOOR_DIE_AFTER, when
# set, kills the engine at the status read after that many. "floor-no-field": no boot_floor in the body at all.
# "floor-hang": every status read after the completion check's never answers.
_FLOOR_HELPERS = '''
_POLLS = [0]
def _floor_body(path):
    import json
    if path == "/version":
        return b'{"schema_changeset_count":3}'
    if path != "/v1/status":
        return b"{}"
    _POLLS[0] += 1
    n = _POLLS[0]
    if MODE == "floor-hang" and n > 1:
        time.sleep(60)
    die = int(os.environ.get("FAKE_FLOOR_DIE_AFTER", "0"))
    if die and n > die:
        os._exit(1)
    body = {"rdr229_completion": {"gate1": {"state": "open"}}}
    if MODE != "floor-no-field":
        held = n > int(os.environ.get("FAKE_FLOOR_CLOSED", "0"))
        body["boot_floor"] = {"held": held, "missing": [] if held else ["gate3_latch", "name_key_drop_move"]}
    return json.dumps(body, separators=(",", ":")).encode()  # unspaced: the script greps "rdr229_completion":{"gate1":


class H(http.server.BaseHTTPRequestHandler):'''

_NEVER = "1000000"


def _floor_engine() -> str:
    src = paths._BIN
    head, dispatch = "class H(http.server.BaseHTTPRequestHandler):", '        if MODE.startswith("completion-"):'
    assert src.count(head) == 1 and src.count(dispatch) == 1, "the fake engine's shape changed; update the splice"
    src = src.replace(head, _FLOOR_HELPERS.lstrip("\n"))
    return src.replace(dispatch, '        if MODE.startswith("floor"):\n            body = _floor_body(self.path)\n        elif MODE.startswith("completion-"):')


@pytest.fixture(autouse=True)
def _floor_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_BIN", _floor_engine())


def _floor_run(tmp_path: Path, *, mode: str = "floor", closed: str = _NEVER, wait_s: int | None = 3,
               die_after: int | None = None, floor_wait: str | None = None):
    env = {"FAKE_FLOOR_CLOSED": closed}
    if die_after is not None:
        env["FAKE_FLOOR_DIE_AFTER"] = str(die_after)
    if floor_wait is not None:
        env["NATIVE_SMOKE_BOOT_FLOOR_WAIT_S"] = floor_wait
    elif wait_s is not None:
        env["NATIVE_SMOKE_BOOT_FLOOR_WAIT_S"] = str(wait_s)
    t0 = time.monotonic()
    proc, calls, started = _run(tmp_path, mode=mode, env_extra=env)
    return proc, proc.stdout + proc.stderr, calls, started, time.monotonic() - t0


def _reap(tmp_path: Path, started: list[int]) -> None:
    for pid in started:
        kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_floor_that_lifts_after_a_few_polls_is_waited_for_and_the_run_goes_on(tmp_path: Path) -> None:
    """The completion check is the first status read, three more find the floor closed, the fifth finds it held: the
    script reports three seconds waited and goes on to the jOOQ runtime path, which the fake does not serve (so the run
    itself ends red later; only the floor lines and getting past them are asserted)."""
    proc, out, calls, started, _ = _floor_run(tmp_path, closed="4", wait_s=30)
    try:
        assert "ok   boot floor held after 3 s" in out, out
        assert "FAIL the engine's boot floor" not in out, out
        assert out.index("RDR-229 boot floor") < out.index("boot floor held after") < out.index("jOOQ runtime path:"), out
        assert calls[-1] == f"rm -f {_container(calls)}", calls
    finally:
        _reap(tmp_path, started)


def test_a_floor_that_never_lifts_fails_naming_boot_floor_and_what_it_waits_for(tmp_path: Path) -> None:
    proc, out, calls, started, _ = _floor_run(tmp_path, wait_s=3)
    try:
        assert proc.returncode == 1, out
        assert "FAIL the engine's boot floor did not lift within 3 s on a fresh store" in out, out
        assert "gate3_latch" in out and "name_key_drop_move" in out, "the line names what the floor waits for"
        assert "jOOQ runtime path:" not in out, "the run stops at the floor, not at a wall of 503s"
        assert calls[-1] == f"rm -f {_container(calls)}", calls
    finally:
        _reap(tmp_path, started)


def test_a_status_with_no_boot_floor_field_fails_bounded_and_says_so(tmp_path: Path) -> None:
    proc, out, _, started, _ = _floor_run(tmp_path, mode="floor-no-field", wait_s=3)
    try:
        assert proc.returncode == 1, out
        assert "FAIL the engine's boot floor did not lift within 3 s" in out, out
        assert "/v1/status has no boot_floor field" in out and "unreachable" not in out, out
        assert "jOOQ runtime path:" not in out, out
    finally:
        _reap(tmp_path, started)


def test_a_status_that_never_answers_fails_bounded_and_says_unreachable(tmp_path: Path) -> None:
    """The poll's curl carries its own time bound, so a connection that hangs cannot outlast the wait."""
    proc, out, _, started, took = _floor_run(tmp_path, mode="floor-hang", wait_s=1)
    try:
        assert proc.returncode == 1, out
        assert "FAIL the engine's boot floor did not lift within 1 s" in out, out
        assert "/v1/status unreachable" in out and "no boot_floor field" not in out, out
        assert took < 60, f"the hung poll was not bounded: {took:.0f} s"
        assert "jOOQ runtime path:" not in out, out
    finally:
        _reap(tmp_path, started)


def test_a_non_numeric_wait_is_refused_before_the_floor_is_polled(tmp_path: Path) -> None:
    proc, out, calls, started, _ = _floor_run(tmp_path, floor_wait="soon")
    try:
        assert proc.returncode == 2, out
        assert "FAIL: NATIVE_SMOKE_BOOT_FLOOR_WAIT_S='soon' is not a whole number of seconds" in out, out
        assert "boot floor held" not in out and "jOOQ runtime path:" not in out, out
        assert calls[-1] == f"rm -f {_container(calls)}", calls
    finally:
        _reap(tmp_path, started)


def test_an_engine_that_dies_during_the_wait_fails_at_once_not_at_the_bound(tmp_path: Path) -> None:
    """The bound here is 600 ticks (30 s of stubbed sleep): a loop that kept polling a dead engine would run all of
    them. The engine answers the completion check and two floor reads, then dies."""
    proc, out, _, started, took = _floor_run(tmp_path, wait_s=600, die_after=3)
    try:
        assert proc.returncode == 1, out
        assert "FAIL the engine exited during the boot-floor wait" in out, out
        assert "did not lift within" not in out and "jOOQ runtime path:" not in out, out
        assert "event=service_started" in out, "the engine's log tail is printed"
        assert took < 15, f"the wait did not stop at the dead engine: {took:.0f} s"
    finally:
        _reap(tmp_path, started)
