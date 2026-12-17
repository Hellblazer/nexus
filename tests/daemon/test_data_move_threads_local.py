# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl: the local supervisor launches the engine with NX_DATA_MOVE_THREADS=3, so the RDR-229 stamp moves run their chunks
on three dml_utils workers instead of one (the chunks move is about 96% HNSW inserts, and four parallel sessions measured 2.8x
faster). An operator's own value wins; a blank one counts as unset.

The engine is launched at one site, ``StorageServiceSupervisor._spawn_service``; the managed engine is never started there, and the
engine reads the variable only when the supervisor's ``NX_ENGINE_LOCAL=1`` is also set, so a managed engine runs one worker.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import nexus.daemon.storage_service_daemon as ssd
from tests.daemon.test_data_move_sleep_local import _spawn_env
from tests.daemon.test_storage_service_daemon import (
    _FakeClock,
    clock,  # noqa: F401 — fixture
    config_dir,  # noqa: F401 — fixture
)

_JAVA = Path(__file__).resolve().parents[2] / "service/src/main/java/dev/nexus/service/datamove/DataMoveWorker.java"


def test_the_env_names_are_the_engines() -> None:
    """The names the supervisor sets are the ones ``DataMoveWorker`` reads. The Java source is in this repository, so its absence
    is a failure, not a skip."""
    assert _JAVA.exists(), f"{_JAVA} is missing: this test reads the engine's variable names from it"
    source = _JAVA.read_text(encoding="utf-8")
    assert ssd.DATA_MOVE_THREADS_ENV == "NX_DATA_MOVE_THREADS"
    assert f'THREADS_ENV = "{ssd.DATA_MOVE_THREADS_ENV}"' in source
    assert 'LOCAL_ENV = "NX_ENGINE_LOCAL"' in source


def test_the_default_is_three_workers() -> None:
    assert ssd.DATA_MOVE_THREADS_DEFAULT == "3"


def test_an_unset_value_launches_the_local_engine_with_three_workers(
    config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ssd.DATA_MOVE_THREADS_ENV, raising=False)
    env = _spawn_env(monkeypatch, config_dir, clock)
    assert env[ssd.DATA_MOVE_THREADS_ENV] == "3"
    assert env["NX_ENGINE_LOCAL"] == "1", "the engine reads the worker count only on a local engine"


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_value_counts_as_unset(
    blank: str, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ssd.DATA_MOVE_THREADS_ENV, blank)
    assert _spawn_env(monkeypatch, config_dir, clock)[ssd.DATA_MOVE_THREADS_ENV] == "3"


@pytest.mark.parametrize("operator_value", ["1", "2", "4", "9", "many"])
def test_an_operators_own_value_wins(
    operator_value: str, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Passed through untouched: the engine clamps it to 1-4 and ignores one that is not a number."""
    monkeypatch.setenv(ssd.DATA_MOVE_THREADS_ENV, operator_value)
    assert _spawn_env(monkeypatch, config_dir, clock)[ssd.DATA_MOVE_THREADS_ENV] == operator_value
