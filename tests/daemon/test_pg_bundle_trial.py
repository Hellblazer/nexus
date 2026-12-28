# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the trial start of a swapped-in bundle does around PostgreSQL itself (nexus-lyfv5): its own failures, the
operator's environment and what it leaves behind. The PostgreSQL steps are faked; ``test_pg_bundle_probe.py`` runs
the same function against the real bundle."""
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.daemon.pg_bundle_probe import probe_bundle
from nexus.db import pg_provision as pp
from nexus.db.pg_upgrade import runner
from nexus.util import process_group


def _faked(monkeypatch, *, start=None, stop=None) -> list[list[str]]:
    """The PostgreSQL steps do nothing; returns the ``PG*`` names set at each start."""
    seen: list[list[str]] = []

    def _start(bins, pgdata, port, **kw):
        seen.append(sorted(n for n in os.environ if n.startswith("PG")))
        if start is not None:
            start(pgdata)

    def _run(cmd, **kw):
        if stop is not None:
            stop(cmd)

    monkeypatch.setattr(pp, "bootstrap_superuser", lambda: "owner")
    monkeypatch.setattr(pp, "_init_cluster", lambda bins, pgdata, user, **kw: pgdata.mkdir(parents=True))
    monkeypatch.setattr(pp, "_configure_cluster", lambda pgdata, port: None)
    monkeypatch.setattr(pp, "_start_cluster", _start)
    monkeypatch.setattr(pp, "_psql", lambda *a, **kw: None)
    monkeypatch.setattr(pp, "_run", _run)
    return seen


def _bins(tmp_path: Path) -> pp.PgBinaries:
    return pp.PgBinaries.from_dir(tmp_path / "bundle" / "bin")


@pytest.fixture
def work(tmp_path) -> Path:
    (tmp_path / "work").mkdir()
    return tmp_path / "work"


def test_a_stop_that_times_out_does_not_replace_a_passed_trial(tmp_path, work, monkeypatch):
    def _times_out(cmd):
        raise subprocess.TimeoutExpired(cmd, 60)

    _faked(monkeypatch, stop=_times_out)

    probe_bundle(_bins(tmp_path), work)

    assert list(work.iterdir()) == []


def test_a_failed_start_says_what_the_trial_servers_log_said(tmp_path, work, monkeypatch):
    def _refuses(pgdata):
        (pgdata / "pg.log").write_text("FATAL:  nx_the_reason\n", encoding="utf-8")
        raise subprocess.CalledProcessError(1, ["pg_ctl"], stderr=b"could not start server")

    _faked(monkeypatch, start=_refuses)

    with pytest.raises(RuntimeError) as failed:
        probe_bundle(_bins(tmp_path), work)

    said = str(failed.value)
    assert "pg_ctl failed (exit 1): could not start server" in said and "nx_the_reason" in said, said
    assert list(work.iterdir()) == []


def test_the_trial_runs_without_the_operators_libpq_variables(tmp_path, work, monkeypatch):
    monkeypatch.setenv("PGHOSTADDR", "203.0.113.1")
    monkeypatch.setenv("PGOPTIONS", "--nx_no_such_setting=1")
    seen = _faked(monkeypatch)

    probe_bundle(_bins(tmp_path), work)

    assert seen == [[]], seen
    assert os.environ["PGHOSTADDR"] == "203.0.113.1" and os.environ["PGOPTIONS"] == "--nx_no_such_setting=1"


def test_nothing_is_left_when_the_superuser_name_cannot_be_resolved(tmp_path, work, monkeypatch):
    _faked(monkeypatch)

    def _no_name():
        raise OSError("no account name")

    monkeypatch.setattr(pp, "bootstrap_superuser", _no_name)

    with pytest.raises(OSError, match="no account name"):
        probe_bundle(_bins(tmp_path), work)

    assert list(work.iterdir()) == []


@pytest.mark.parametrize("outcome", ["pass", "stop-timeout", "start-failure"])
def test_windows_trial_keeps_its_job_until_after_stop(tmp_path, work, monkeypatch, outcome):
    """nexus-3rc7t.32. Only pg_ctl start needs the long-lived job. Its children outlive it."""
    events = []
    bins = _bins(tmp_path)

    def spawn(cmd, *, cwd, env, stdout):
        assert cmd[0] == str(bins.pg_ctl) and cmd[-2:] == ["start", "-w"]
        assert not stdout.closed
        events.append("spawn")
        return SimpleNamespace(wait=lambda timeout: 0), 123

    def start(bins, pgdata, port, *, popen):
        pp._pg_ctl_start_detached(bins, pgdata, port, platform="win32", popen=popen)
        if outcome == "start-failure":
            raise RuntimeError("start failed")

    def stop(cmd):
        events.append("stop")
        if outcome == "stop-timeout":
            raise subprocess.TimeoutExpired(cmd, 60)

    _faked(monkeypatch, stop=stop)
    monkeypatch.setattr(pp, "_start_cluster", start)
    monkeypatch.setattr(pp, "_psql", lambda *args: events.append("psql"))
    monkeypatch.setattr(runner, "spawn_program", spawn)
    monkeypatch.setattr(process_group, "release", events.append)
    if outcome == "start-failure":
        with pytest.raises(RuntimeError, match="start failed"):
            probe_bundle(bins, work)
        assert events == ["spawn", "stop", 123]
    else:
        probe_bundle(bins, work)
        assert events == ["spawn", "psql", "stop", 123]
    assert list(work.iterdir()) == []
