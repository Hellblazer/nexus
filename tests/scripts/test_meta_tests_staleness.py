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
from tests._module_seam import setattr_in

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


def _write_manifest(repo: Path, *, built_at: datetime | str | int | None, built_from: str = "abc1234", skip: int = 0,
                    incomplete: bool = False) -> None:
    """A manifest that records every meta-test's current hash, less the first ``skip`` tests."""
    tests = {}
    for i, test in enumerate(sorted(mt.python_meta_tests(repo))):
        if i < skip:
            continue
        tests[test] = {"sha256": mt.surface_hash(repo, test), "opened": ["pyproject.toml"], "statted": [],
                       "listed": [], "prefixes": [], "opaque": [],
                       **({"incomplete": "a skip, so part of it never ran"} if incomplete else {})}
    manifest: dict = {"built_from": built_from, "trace_version": mt.trace_version(repo), "tests": tests}
    if built_at is not None:
        manifest["built_at"] = built_at.isoformat() if isinstance(built_at, datetime) else built_at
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


def test_tests_that_run_whatever_the_diff_by_design_count_toward_the_alarm_and_are_named_apart(tmp_path: Path) -> None:
    """The alarm is the total that fall to run-all, as the bead says; the line splits stale from by-design so a
    reader sees whether a rebuild would help."""
    repo = _make_repo(tmp_path, n=mt.STALE_RUN_ALL_LINE + 1)
    _write_manifest(repo, built_at=NOW - timedelta(days=1), incomplete=True)
    s = mt.staleness(repo, now=NOW)
    assert s.run_all == mt.STALE_RUN_ALL_LINE + 1
    assert s.stale == 0
    assert s.over_run_all and not s.over_age and s.alarm
    assert "0 stale or missing from the manifest, 31 by design" in s.line()
    assert "ALARM (31 tests fall to run-all)" in s.line()


def test_by_design_run_all_at_the_line_raises_no_alarm(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, n=mt.STALE_RUN_ALL_LINE)
    _write_manifest(repo, built_at=NOW - timedelta(days=1), incomplete=True)
    assert not mt.staleness(repo, now=NOW).alarm


def test_a_manifest_traced_by_another_recipe_counts_every_test_as_stale(repo: Path) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=1))
    manifest = mt.load_manifest(repo / mt.MANIFEST)
    manifest["trace_version"] = "0" * 64
    s = mt.staleness(repo, manifest=manifest, now=NOW)
    assert s.run_all == s.stale == 3
    assert "trace recipe" in next(iter(s.run_all_tests.values()))


@pytest.mark.parametrize("stamp", [(NOW + timedelta(days=30)).isoformat(), (NOW + timedelta(days=2)).isoformat()])
def test_a_built_at_from_the_future_dates_nothing_and_alarms_as_unknown(repo: Path, stamp: str) -> None:
    _write_manifest(repo, built_at=stamp)
    s = mt.staleness(repo, now=NOW)
    assert s.age_days is None and s.over_age
    assert "age unknown" in s.line()


def test_a_built_at_a_few_hours_ahead_of_the_clock_is_a_fresh_manifest(repo: Path) -> None:
    _write_manifest(repo, built_at=NOW + timedelta(hours=3))
    s = mt.staleness(repo, now=NOW)
    assert s.age_days == 0.0 and not s.alarm


@pytest.mark.parametrize("stamp", [12345, ["2026-12-01"], {"at": 1}, "yesterday", True])
def test_a_built_at_that_is_not_a_time_is_undatable_and_never_raises(repo: Path, stamp: object) -> None:
    _write_manifest(repo, built_at=stamp)  # type: ignore[arg-type]
    s = mt.staleness(repo, now=NOW)
    assert s.age_days is None and s.over_age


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
    assert mt.main(["staleness", "--repo", str(repo), "--now", NOW.isoformat()]) == 0
    out = capsys.readouterr().out
    assert "ALARM" in out and "owner release" in out and "report mode" in out
    assert "1 of 3 meta-tests fall to run-all" in out


def test_the_staleness_command_json_carries_the_fields_a_runner_reads(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=1))
    assert mt.main(["staleness", "--repo", str(repo), "--json", "--now", NOW.isoformat()]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["run_all"] == 0 and data["alarm"] is False and data["known"] == 3
    assert data["age_days"] == pytest.approx(1.0)
    assert data["alarm_lines"] == {"run_all": mt.STALE_RUN_ALL_LINE, "age_days": mt.STALE_AGE_DAYS_LINE}


def test_select_prints_the_staleness_line(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=40))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert mt.main(["select", "--repo", str(repo), "--names-from-stdin"]) == 0
    assert "meta-surfaces staleness" in capsys.readouterr().out


def test_select_computes_the_selection_once_and_the_report_reuses_it(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=1))
    calls: list[int] = []
    real = mt.select

    def counting(*a, **k):  # noqa: ANN002, ANN003
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(mt, "select", counting)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert mt.main(["select", "--repo", str(repo), "--names-from-stdin"]) == 0
    assert calls == [1]
    assert "meta-surfaces staleness" in capsys.readouterr().out


def test_run_computes_the_selection_once_and_prints_the_line(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=1))
    calls: list[int] = []
    real = mt.select

    def counting(*a, **k):  # noqa: ANN002, ANN003
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(mt, "select", counting)
    assert mt.main(["run", "--repo", str(repo), "--base", "main"]) == 0
    assert calls == [1]
    assert "meta-surfaces staleness" in capsys.readouterr().out


def test_build_stamps_the_time_it_ran() -> None:
    stamp = mt.built_at_now()
    assert datetime.fromisoformat(stamp).tzinfo is not None


def test_the_tracing_run_keeps_report_mode_class_a_tests_in_so_their_surface_is_recorded(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it, a file whose repo scan is class_a is traced with the scan deselected, shows as a complete
    trace with a tiny surface, and a diff that reaches what it scans never selects it."""
    assert "not class_a" in mt.META_RUN
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):  # noqa: ANN001, ANN003
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="1 passed in 0.01s\n", stderr="")

    setattr_in(monkeypatch, mt, "subprocess.run", fake_run)
    mt._trace_one(repo, "tests/test_scan.py", tmp_path / "out", [])
    assert len(seen) == 1
    argv = " ".join(seen[0])
    assert "class_a" not in argv
    assert "(lint or census)" in argv and "not integration and not slow" in argv
    assert "tests._surface_trace" in argv and seen[0][-1] == "tests/test_scan.py"


def test_a_naive_now_is_read_as_utc_not_a_type_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``--now 2026-12-15T12:00:00`` (no offset) used to raise TypeError comparing a naive clock with the manifest's aware timestamp."""
    _write_manifest(repo, built_at=NOW - timedelta(days=40))
    assert mt.main(["staleness", "--repo", str(repo), "--json", "--now", "2026-12-15T12:00:00"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["age_days"] == pytest.approx(40.0) and data["alarm"] is True
    assert mt.staleness(repo, now=NOW.replace(tzinfo=None)).age_days == pytest.approx(40.0), "the function takes a naive clock too"


def test_select_json_carries_the_staleness_report_so_a_runner_need_not_select_twice(repo: Path, capsys: pytest.CaptureFixture[str],
                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    _write_manifest(repo, built_at=NOW - timedelta(days=40))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert mt.main(["select", "--repo", str(repo), "--names-from-stdin", "--json"]) == 0
    picked = json.loads(capsys.readouterr().out)
    assert picked["staleness"]["alarm"] is True and picked["staleness"]["line"].startswith("meta-surfaces staleness"), picked["staleness"]
    assert picked["known"] == 3
