# SPDX-License-Identifier: AGPL-3.0-or-later
"""Filesystem boundaries for the Windows migration job."""
import os
from pathlib import Path

import pytest

from nexus._winsec import owner_only_problem
from nexus.daemon import replace_guard
from nexus.db.pg_upgrade import status
from nexus.db.pg_upgrade.job import PgUpgradeRefused, UpgradeJob
from tests._module_seam import setattr_in
from tests.db._pg_major_job_fakes import FakeSteps


def test_transient_sharing_violation_preserves_status(tmp_path, monkeypatch):
    observation = status.Observation(tmp_path, 17, 19)
    observation.publish("copy", now=100)
    attempts = []

    def replace(source, target):
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("held by reader")
        os.replace(source, target)

    setattr_in(monkeypatch, status, "os.replace", replace)
    monkeypatch.setattr(replace_guard, "_is_windows", lambda platform: True)
    monkeypatch.setattr(replace_guard, "RETRY_DELAYS_S", (0,))
    observation.publish("complete", now=101)
    assert attempts == [observation.path, observation.path]
    assert status.read_status(tmp_path, now=102)["phase"] == "complete"
    assert owner_only_problem(observation.path, observation.path.stat().st_mode) is None


def test_offline_status_without_posix_flags(tmp_path, monkeypatch):
    observation = status.Observation(tmp_path, 17, 19)
    observation.publish("validating", now=1)
    for flag in ("O_NOFOLLOW", "O_NONBLOCK"):
        if hasattr(os, flag):
            setattr_in(monkeypatch, status, "os." + flag, 0)
    assert status.read_status(tmp_path, now=2)["phase"] == "validating"
    monkeypatch.setattr(Path, "is_junction", lambda path: path == observation.path)
    assert status.read_status(tmp_path, now=2)["state"] == "unknown"


def test_discard_refuses_directory_junction(tmp_path, monkeypatch):
    candidate = tmp_path / "postgres.next"
    candidate.mkdir()
    marker = candidate / "PG_VERSION"
    marker.write_text("19", encoding="ascii")
    monkeypatch.setattr(Path, "is_junction", lambda path: path == candidate)
    with pytest.raises(PgUpgradeRefused, match="junction"):
        UpgradeJob(tmp_path, FakeSteps(tmp_path))._discard(candidate)
    assert marker.read_text(encoding="ascii") == "19"
