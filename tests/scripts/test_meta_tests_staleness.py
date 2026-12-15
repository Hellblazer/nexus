# SPDX-License-Identifier: AGPL-3.0-only
"""scripts/meta_tests.py staleness: the manifest age and how many meta-tests fall to run-all.

Report mode, owner release (nexus-zzbtl.3). The incident it answers: tests/meta_surfaces.json.gz
went unbuilt for four weeks and selection degraded to run-all for 267 tests. Everything here runs
over a throwaway git repo with a hand-made manifest and a fixed clock; no network.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import meta_tests as mt

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
LINT = "import pytest\npytestmark = pytest.mark.lint\n\ndef test_it():\n    pass\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _make_repo(tmp_path: Path, n: int = 3) -> Path:
    r = tmp_path / "r"
    (r / "tests").mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    for i in range(n):
        (r / "tests" / f"test_m{i}.py").write_text(LINT)
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


def _write_manifest(repo: Path, *, built_at: datetime | None, built_from: str = "abc1234", skip: int = 0,
                    incomplete: bool = False) -> None:
    """A manifest that records every meta-test's current hash, less the first ``skip`` tests."""
    tests = {}
    for i, test in enumerate(sorted(mt.python_meta_tests(repo))):
        if i < skip:
            continue
        tests[test] = {"sha256": mt.surface_hash(repo, test), "opened": ["pyproject.toml"], "statted": [],
                       "listed": [], "prefixes": [], "opaque": [],
                       **({"incomplete": "a skip, so part of it never ran"} if incomplete else {})}
    manifest: dict = {"built_from": built_from, "tests": tests}
    if built_at is not None:
        manifest["built_at"] = built_at.isoformat()
    mt.write_manifest(repo / mt.MANIFEST, manifest)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _make_repo(tmp_path)


def test_fresh_manifest_raises_no_alarm(repo: Path) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=2))
    s = mt.staleness(repo, now=NOW)
    assert s.run_all == 0
    assert s.known == 3
    assert s.age_days == pytest.approx(2.0)
    assert not s.over_run_all and not s.over_age and not s.alarm
    assert "ALARM" not in s.line()
    assert "owner release" in s.line()


def test_stale_hashes_are_counted_and_named_with_the_manifest_age(repo: Path) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=27))
    # A test file changes after the build: its recorded hash no longer matches.
    (repo / "tests" / "test_m0.py").write_text(LINT + "\n# edited\n")
    # And a new meta-test the manifest has never seen.
    (repo / "tests" / "test_new.py").write_text(LINT)
    s = mt.staleness(repo, now=NOW)
    assert s.known == 4
    assert s.run_all == 2 and s.stale == 2
    assert sorted(s.run_all_tests) == ["tests/test_m0.py", "tests/test_new.py"]
    assert s.age_days == pytest.approx(27.0)
    assert s.over_age and not s.over_run_all and s.alarm
    line = s.line()
    assert "2 of 4 meta-tests fall to run-all" in line
    assert "27.0 days" in line
    assert "ALARM" in line


def test_run_all_count_alarms_on_its_own_when_the_manifest_is_young(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, n=mt.STALE_RUN_ALL_LINE + 2)
    _write_manifest(repo, built_at=NOW - timedelta(days=1), skip=mt.STALE_RUN_ALL_LINE + 1)
    s = mt.staleness(repo, now=NOW)
    assert s.run_all == s.stale == mt.STALE_RUN_ALL_LINE + 1
    assert s.over_run_all and not s.over_age and s.alarm


def test_tests_that_run_whatever_the_diff_by_design_are_reported_but_are_not_staleness(tmp_path: Path) -> None:
    """A fresh manifest still has tests an incomplete trace or an opaque subprocess sends to run-all;
    a rebuild cannot clear them, so they must not raise the alarm."""
    repo = _make_repo(tmp_path, n=mt.STALE_RUN_ALL_LINE + 1)
    _write_manifest(repo, built_at=NOW - timedelta(days=1), incomplete=True)
    s = mt.staleness(repo, now=NOW)
    assert s.run_all == mt.STALE_RUN_ALL_LINE + 1
    assert s.stale == 0
    assert not s.alarm
    assert "0 stale or missing from the manifest, 31 by design" in s.line()


def test_alarm_lines_are_above_not_at(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, n=mt.STALE_RUN_ALL_LINE)
    _write_manifest(repo, built_at=NOW - timedelta(days=mt.STALE_AGE_DAYS_LINE), skip=mt.STALE_RUN_ALL_LINE)
    s = mt.staleness(repo, now=NOW)
    assert s.stale == mt.STALE_RUN_ALL_LINE
    assert s.age_days == pytest.approx(mt.STALE_AGE_DAYS_LINE)
    assert not s.alarm


def test_no_manifest_means_every_test_falls_to_run_all_and_the_age_is_unknown(repo: Path) -> None:
    s = mt.staleness(repo, now=NOW)
    assert s.run_all == s.stale == s.known == 3
    assert s.age_days is None
    assert s.over_age
    assert "no manifest" in s.line()


def test_age_falls_back_to_the_built_from_commit_date(repo: Path) -> None:
    date = "2026-12-01T12:00:00+00:00"
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "old"], check=True,
                   capture_output=True, env=env)
    sha = _git(repo, "rev-parse", "HEAD").strip()
    _write_manifest(repo, built_at=None, built_from=sha)
    s = mt.staleness(repo, now=NOW)
    assert s.age_days == pytest.approx(14.0)
    assert s.built_from == sha


def test_age_falls_back_to_the_last_commit_of_the_manifest_when_built_from_is_unknown(repo: Path) -> None:
    # A build on a lab copy records a sha this repo never holds.
    date = "2026-12-05T12:00:00+00:00"
    _write_manifest(repo, built_at=None, built_from="f" * 40)
    _git(repo, "add", mt.MANIFEST)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "manifest"], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
    s = mt.staleness(repo, now=NOW)
    assert s.age_days == pytest.approx(10.0)


def test_the_staleness_command_reports_and_exits_zero_even_when_alarmed(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=40))
    (repo / "tests" / "test_m1.py").write_text(LINT + "# edited\n")
    assert mt.main(["staleness", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "ALARM" in out and "owner release" in out and "report mode" in out
    assert "1 of 3 meta-tests fall to run-all" in out


def test_the_staleness_command_json_carries_the_fields_a_runner_reads(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_manifest(repo, built_at=datetime.now(timezone.utc) - timedelta(days=1))
    assert mt.main(["staleness", "--repo", str(repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["run_all"] == 0 and data["alarm"] is False and data["known"] == 3
    assert data["alarm_lines"] == {"run_all": mt.STALE_RUN_ALL_LINE, "age_days": mt.STALE_AGE_DAYS_LINE}


def test_select_prints_the_staleness_line(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=40))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert mt.main(["select", "--repo", str(repo), "--names-from-stdin"]) == 0
    assert "meta-surfaces staleness" in capsys.readouterr().out


def test_build_stamps_the_time_it_ran() -> None:
    stamp = mt.built_at_now()
    assert datetime.fromisoformat(stamp).tzinfo is not None


def test_the_tracing_run_keeps_report_mode_class_a_tests_in_so_their_surface_is_recorded() -> None:
    """Without it, a file whose repo scan is class_a is traced with the scan deselected, shows as a complete
    trace with a tiny surface, and a diff that reaches what it scans never selects it."""
    assert "not class_a" in mt.META_RUN
    assert "class_a" not in mt.TRACE_RUN
    assert "(lint or census)" in mt.TRACE_RUN and "not integration and not slow" in mt.TRACE_RUN
