# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-3rc7t.32. PostgreSQL 19 trial shutdown on all platforms and Windows Job Object recovery."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus.daemon import pg_bundle_next, pg_bundle_probe
from nexus.daemon.service_registry import pid_running, wait_for_exit
from nexus.db import pg_bundle
from tests._child_process import stop_and_remove_cluster
from tests.daemon._major_assets import assets

pytestmark = pytest.mark.integration


def test_staged_pg19_trial_stops_and_removes_its_cluster(tmp_path):
    tree = pg_bundle_next.next_bundle_root(tmp_path)
    pg_bundle.extract_bundle(assets().target, tree)
    stopped = []
    stop = pg_bundle_probe._stop

    def observe_stop(bins, pgdata):
        try:
            pid = int((pgdata / "postmaster.pid").read_text(encoding="utf-8").splitlines()[0])
            assert pid_running(pid)
            stopped.append(pid)
        finally:
            stop(bins, pgdata)

    with patch.object(pg_bundle_probe, "_stop", observe_stop):
        pg_bundle_next._trial_start(tmp_path, tree)
    assert len(stopped) == 1
    assert not wait_for_exit(stopped, timeout_s=10)
    assert not list(tmp_path.glob("pg-probe-*"))


def _trial(work: Path, crash: bool) -> None:
    def failed_stop(bins, pgdata):
        pid = int((pgdata / "postmaster.pid").read_text(encoding="utf-8").splitlines()[0])
        assert pid_running(pid)
        (work / "trial.pid").write_text(str(pid), encoding="ascii")
        if crash:
            os._exit(71)  # bypass the probe's finally while PostgreSQL is still running
        # No pg_ctl stop. The job must reap it even while this interpreter stays alive.

    with patch.object(pg_bundle_probe, "_stop", failed_stop):
        pg_bundle_next._trial_start(work, pg_bundle_next.next_bundle_root(work))
    assert not wait_for_exit([int((work / "trial.pid").read_text(encoding="utf-8"))], timeout_s=10)


@pytest.mark.skipif(sys.platform != "win32", reason="requires a native Windows Job Object")
@pytest.mark.parametrize("crash", [True, False], ids=["owner-death", "failed-stop"])
def test_no_trial_postmaster_survives(tmp_path, crash):
    tree = pg_bundle_next.next_bundle_root(tmp_path)
    bin_dir = pg_bundle.extract_bundle(assets().target, tree)
    try:
        command = (
            "import sys; from pathlib import Path; from tests.daemon.test_pg_major_probe_windows import _trial; "
            f"_trial(Path(sys.argv[1]), {crash})"
        )
        result = subprocess.run(
            [sys.executable, "-c", command, str(tmp_path)], stdin=subprocess.DEVNULL, timeout=180, check=False,
        )
        assert result.returncode == (71 if crash else 0)
        pid = int((tmp_path / "trial.pid").read_text(encoding="utf-8"))
        assert not wait_for_exit([pid], timeout_s=10), f"trial PostgreSQL {pid} survived"
    finally:
        for data in tmp_path.glob("pg-probe-*/data"):
            if (data / "postmaster.pid").exists():
                stop_and_remove_cluster(bin_dir / "pg_ctl.exe", data)
