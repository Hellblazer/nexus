# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-880-upgrade-floor-wait (Sam 2026-12-14, "Fast moves on local"): the local supervisor launches the engine
with NX_DATA_MOVE_SLEEP_MS=0, so every registered data move (the RDR-229 stamps among them) runs without its registered pause (the
chunks move pauses 20 s per 100 rows, hours on a real store). An operator's own value wins; a blank one counts as unset.

The engine is launched at one site, ``StorageServiceSupervisor._spawn_service``; the managed engine is never started there, so it keeps
each move's own pacing. The behaviour tests below carry that guarantee.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import nexus.daemon.storage_service_daemon as ssd
from tests.daemon.test_storage_service_daemon import (
    _FakeClock,
    _FakeProc,
    _make_supervisor,
    clock,  # noqa: F401 — fixture
    config_dir,  # noqa: F401 — fixture
)


def _spawn_env(monkeypatch: pytest.MonkeyPatch, config_dir: Path, clock: _FakeClock) -> dict[str, str]:
    captured: dict = {}

    def _fake_popen(argv, **kw):
        captured.update(kw)
        return _FakeProc(pid=49204)

    monkeypatch.setattr(ssd, "_popen", _fake_popen)
    monkeypatch.setattr(ssd, "_allocate_free_port", lambda: 18079)
    _make_supervisor(config_dir, clock)._spawn_service()
    return captured["env"]


def test_the_env_name_is_the_engines() -> None:
    """The name the supervisor sets is the one ``DataMoveWorker`` reads. The Java source is in this repository, so its absence is a
    failure, not a skip."""
    java = Path(__file__).resolve().parents[2] / "service/src/main/java/dev/nexus/service/datamove/DataMoveWorker.java"
    assert java.exists(), f"{java} is missing: this test reads the engine's variable name from it"
    assert ssd.DATA_MOVE_SLEEP_ENV == "NX_DATA_MOVE_SLEEP_MS"
    assert f'SLEEP_ENV = "{ssd.DATA_MOVE_SLEEP_ENV}"' in java.read_text(encoding="utf-8")


def test_an_unset_value_launches_the_local_engine_with_no_pause(
    config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ssd.DATA_MOVE_SLEEP_ENV, raising=False)
    assert _spawn_env(monkeypatch, config_dir, clock)[ssd.DATA_MOVE_SLEEP_ENV] == "0"


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_value_counts_as_unset(
    blank: str, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ssd.DATA_MOVE_SLEEP_ENV, blank)
    assert _spawn_env(monkeypatch, config_dir, clock)[ssd.DATA_MOVE_SLEEP_ENV] == "0"


@pytest.mark.parametrize("operator_value", ["2000", "0", "60000", "20000"])
def test_an_operators_own_value_wins(
    operator_value: str, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ssd.DATA_MOVE_SLEEP_ENV, operator_value)
    assert _spawn_env(monkeypatch, config_dir, clock)[ssd.DATA_MOVE_SLEEP_ENV] == operator_value
