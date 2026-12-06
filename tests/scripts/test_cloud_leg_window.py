# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-srl9e,nexus-ge349; tests/e2e/lib/cloud_leg.py
# class: A
"""The cloud-leg window check (``check_window`` in tests/e2e/lib/cloud_leg.py), split from test_cloud_leg.py.

Every instant is an offset resolved against the clock when the test runs, never when the module is collected;
``late`` injects a delay through ``check_window``'s ``now`` seam.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from tests._cloud_leg_window import marker as _marker
from tests._cloud_leg_window import now as _now
from tests._module_seam import setattr_in

LEG_PY = Path(__file__).resolve().parents[2] / "tests" / "e2e" / "lib" / "cloud_leg.py"

_spec = importlib.util.spec_from_file_location("cloud_leg_window_under_test", LEG_PY)
cl = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cl  # a dataclass in the script resolves its module here; own name, so test_cloud_leg's copy is untouched
_spec.loader.exec_module(cl)


def test_window_in_effect_is_accepted(tmp_path: Path) -> None:
    _marker(tmp_path)
    assert "in effect" in cl.check_window("w1", tmp_path)


@pytest.mark.parametrize("why, wid, over, fragment", [
    ("no id", "", {}, "no announced cloud window"),
    ("path traversal id", "../x", {}, "no announced cloud window"),
    ("no marker file", "nope", {}, "does not exist"),
    ("marker names another window", "w1", {"window": "w2"}, "names window"),
    ("wrong scope", "w1", {"scope": "other"}, "scope"),
    ("wrong tenant", "w1", {"tenant": "nexus"}, "tenant"),
    ("expired", "w1", {"expires_at": timedelta(minutes=-1)}, "not in effect"),
    ("not yet open", "w1", {"opened_at": timedelta(hours=1), "expires_at": timedelta(hours=2)}, "not in effect"),
    ("unreadable instant", "w1", {"expires_at": "tomorrow"}, "readable"),
    ("longer than 4h", "w1", {"expires_at": timedelta(hours=5)}, "more than"),
])
@pytest.mark.parametrize("late", [timedelta(0), timedelta(minutes=90), timedelta(hours=2)],
                         ids=["now", "clock-90m-late", "clock-2h-late"])
def test_window_refusals(tmp_path: Path, why: str, wid: str, over: dict, fragment: str, late: timedelta) -> None:
    now = _now() + late
    _marker(tmp_path, "w1", at=now, **over)
    with pytest.raises(cl.Refusal, match=fragment):
        cl.check_window(wid, tmp_path, now=now)


def test_window_in_effect_holds_when_the_clock_runs_late(tmp_path: Path) -> None:
    now = _now() + timedelta(hours=2)
    _marker(tmp_path, at=now)
    assert "in effect" in cl.check_window("w1", tmp_path, now=now)


def test_window_marker_must_be_0600_and_the_users_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    m = _marker(tmp_path)
    m.chmod(0o644)
    with pytest.raises(cl.Refusal, match="0600"):
        cl.check_window("w1", tmp_path)
    m.chmod(0o600)
    cl.check_window("w1", tmp_path)
    setattr_in(monkeypatch, cl, "os.getuid", lambda: os.stat(m).st_uid + 1)
    with pytest.raises(cl.Refusal, match="owned by the current user"):
        cl.check_window("w1", tmp_path)
