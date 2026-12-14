# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-880-upgrade-floor-wait (Sam 2026-12-14, "Fast moves on local"): the local supervisor launches the engine
with NX_DATA_MOVE_SLEEP_MS=0, so the RDR-229 stamp moves run without their registered pause (the chunks move
pauses 20 s per 100 rows, hours on a real store). An operator's own value wins; a blank one counts as unset.

Why only the supervisor: the engine is launched at exactly one site, ``StorageServiceSupervisor._spawn_service``
(the one ``_popen`` of the module, jar and native binary, every platform, first start, restart and respawn alike).
The managed engine is never started there, so it keeps each move's own pacing. A second ``_popen`` or a launch
outside this module would carry no override: the census below fails on either.
"""
from __future__ import annotations

import re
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


def test_the_env_name_is_the_engines(config_dir: Path, clock: _FakeClock) -> None:
    assert ssd.DATA_MOVE_SLEEP_ENV == "NX_DATA_MOVE_SLEEP_MS"
    java = Path(__file__).resolve().parents[2] / "service/src/main/java/dev/nexus/service/datamove/DataMoveWorker.java"
    if java.exists():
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


def test_the_managed_engine_is_not_started_by_this_supervisor() -> None:
    """The managed (cloud) engine is deployed, never launched here, so it never sees the override.

    The supervisor's own launch also forces NX_ENGINE_LOCAL=1, the engine's marker that it is the local one; the
    two settings are set side by side, so a launch that carries one carries the other.
    """
    src = Path(ssd.__file__).read_text(encoding="utf-8")
    spawn = src[src.index("def _spawn_service"):]
    spawn = spawn[: spawn.index("\n    def ", 10)]
    assert 'env["NX_ENGINE_LOCAL"] = "1"' in spawn
    assert "DATA_MOVE_SLEEP_ENV" in spawn


def test_every_engine_launch_goes_through_spawn_service() -> None:
    """One ``_popen`` call in the module, inside ``_spawn_service``; no other source file launches the engine."""
    src = Path(ssd.__file__).read_text(encoding="utf-8")
    calls = [m.start() for m in re.finditer(r"(?<![\w.])_popen\(", src)]
    spawn_start = src.index("def _spawn_service")
    spawn_end = src.index("\n    def ", spawn_start + 10)
    assert len(calls) == 1, f"{len(calls)} _popen( call sites: each must carry the data-move pause"
    assert spawn_start < calls[0] < spawn_end

    root = Path(ssd.__file__).resolve().parents[1]
    marker = "NX_SERVICE_PARENT_DEATH_EXIT"
    others = sorted(
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if p != Path(ssd.__file__).resolve() and marker in p.read_text(encoding="utf-8", errors="replace")
    )
    assert others == [], f"another module builds an engine launch environment: {others}"
